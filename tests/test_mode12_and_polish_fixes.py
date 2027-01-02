# -*- coding: utf-8 -*-
"""Regression suite for Mode 12 audio/cutout/delivery/prop/thumbnail fixes and Modes 05/06/07/12 visual polish."""
from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from engine.cutout_drama import audio_mixer as am12  # noqa: E402
from engine.cutout_drama import delivery as dlv12  # noqa: E402
from engine.cutout_drama import scene_renderer as sr12  # noqa: E402
from engine.cutout_drama import story_writer as sw12  # noqa: E402
import asset_scene_director as asd  # noqa: E402
import dharma_hybrid_engine as dhe_core  # noqa: E402
import dharma_hyperframes_engine as dhe  # noqa: E402
import diecut_raw_characters as diecut  # noqa: E402
import shared_media_core as smc  # noqa: E402
import thai_tts_normalizer as ttn  # noqa: E402


class TestMode12AudioConsistencyAndPronunciation(unittest.TestCase):
    def test_single_engine_consistency_guard_rejects_mixed_engines(self) -> None:
        mixed_timelines = [
            {
                "chapter_id": 1,
                "shots": [
                    {
                        "shot_id": "ch01_s01",
                        "speaker": "pete",
                        "lines": [
                            {"speaker": "pete", "text": "เฮ้ย", "engine": "gemini_tts:gemini-2.5-flash-preview-tts"},
                            {"speaker": "pete", "text": "ทำไมกลับมาวันแรก", "engine": "edge_tts_fallback"},
                        ],
                    }
                ],
            }
        ]
        rep = am12.validate_episode_voice_consistency(mixed_timelines)
        self.assertFalse(rep["ok"])
        self.assertIn("pete", rep["mixed_speakers"])
        with self.assertRaises(RuntimeError):
            am12.assert_episode_voice_consistency(mixed_timelines)

    def test_single_engine_consistency_guard_passes_pure_gemini(self) -> None:
        pure_timelines = [
            {
                "chapter_id": 1,
                "shots": [
                    {
                        "shot_id": "ch01_s01",
                        "speaker": "narrator",
                        "lines": [
                            {"speaker": "narrator", "text": "เช้าวันแรก", "engine": "gemini_tts:gemini-2.5-flash-preview-tts"},
                            {"speaker": "pete", "text": "นี่หว่า", "engine": "gemini_tts:gemini-2.5-flash-preview-tts"},
                            {"speaker": "ton", "text": "ลุยเลย", "engine": "gemini_tts:gemini-2.5-flash-preview-tts"},
                        ],
                    }
                ],
            }
        ]
        rep = am12.validate_episode_voice_consistency(pure_timelines)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["episode_families"], ["gemini_tts"])
        self.assertEqual(rep["mixed_speakers"], [])
        am12.assert_episode_voice_consistency(pure_timelines)

    def test_group_consecutive_same_speaker_lines(self) -> None:
        lines = [
            {"speaker": "pete", "text": "เดี๋ยวนะ", "emotion": "shock", "type": "dialogue", "voice_id": "Puck"},
            {"speaker": "pete", "text": "นี่มันวันที่หนึ่งนี่หว่า", "emotion": "shock", "type": "dialogue", "voice_id": "Puck"},
            {"speaker": "ton", "text": "เออใช่แล้ว", "emotion": "happy", "type": "dialogue", "voice_id": "Fenrir"},
            {"speaker": "pete", "text": "เอาจริงดิ", "emotion": "determined", "type": "dialogue", "voice_id": "Puck"},
        ]
        groups = am12.group_consecutive_shot_lines(lines)
        self.assertEqual(len(groups), 3)
        self.assertEqual(len(groups[0]), 2)
        self.assertEqual(groups[0][0][1]["speaker"], "pete")
        self.assertEqual(groups[1][0][1]["speaker"], "ton")
        self.assertEqual(groups[2][0][1]["speaker"], "pete")

    def test_gemini_tts_multi_round_backoff_and_key_rotation(self) -> None:
        # Simulate 429 on first full round across 2 keys, then 200 OK PCM on round 2
        import os
        import base64
        import requests

        pcm_2s = b"\x01\x00" * (24000 * 2)
        b64_pcm = base64.b64encode(pcm_2s).decode("ascii")
        calls = []

        class _FakeResp:
            def __init__(self, code: int, payload: dict):
                self.status_code = code
                self._payload = payload
                self.text = json.dumps(payload)

            def json(self):
                return self._payload

        def _fake_post(url, json=None, timeout=None):
            calls.append(url)
            if len(calls) <= 2:
                return _FakeResp(429, {"error": {"message": "RESOURCE_EXHAUSTED"}})
            return _FakeResp(
                200,
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"inlineData": {"mimeType": "audio/L16;rate=24000", "data": b64_pcm}}
                                ]
                            }
                        }
                    ]
                },
            )

        # Non-zero 1.5s sine-like int16 PCM at 24kHz so _trim_silence_safe keeps audio >= 0.25s
        t = np.linspace(0.0, 1.5, int(24000 * 1.5), endpoint=False, dtype=np.float32)
        pcm_arr = (np.sin(2.0 * np.pi * 440.0 * t) * 12000.0).astype("<i2")
        b64_pcm = base64.b64encode(pcm_arr.tobytes()).decode("ascii")

        with mock.patch.dict(am12._KEY_COOLDOWN_UNTIL, {}, clear=True), \
             mock.patch.dict(am12._KEY_LAST_USED_AT, {}, clear=True), \
             mock.patch.object(am12.requests, "post", side_effect=_fake_post), \
             mock.patch.object(am12.time, "sleep") as m_sleep:
            res = am12._synthesize_gemini_tts_shot(
                "ทดสอบเสียงพากย์ไทยแบบต่อเนื่อง",
                "pete",
                mood="tense_clock",
                emotion="determined",
                line_type="dialogue",
                keys=["KEY_A", "KEY_B"],
                max_rounds=3,
                backoff_base_sec=6.0,
            )
        self.assertIsNotNone(res)
        samples, engine = res
        self.assertGreater(len(samples), 12000)
        self.assertTrue(str(engine).startswith("gemini_tts:"))
        self.assertEqual(len(calls), 3)
        self.assertGreaterEqual(m_sleep.call_count, 1)

    def test_thai_pronunciation_normalization_terms(self) -> None:
        sample = "นี่หว่า สอบ TGAT TPAT แคลคูลัส ชีตสรุป"
        norm_m12 = am12.normalize_mode12_tts_text(sample)
        for token in ("นี่หว่า", "ทีแกต", "ทีแพต", "แคลคูลัส", "ชีตสรุป"):
            self.assertIn(token, norm_m12)
        self.assertNotIn("TGAT", norm_m12)
        self.assertNotIn("TPAT", norm_m12)

        norm_shared = ttn.normalize_for_tts(sample, mode="ANIME")
        for token in ("นี่หว่า", "ทีแกต", "ทีแพต", "แคลคูลัส", "ชีตสรุป"):
            self.assertIn(token, norm_shared)


class TestMode12CutoutCleanup(unittest.TestCase):
    def test_all_m12_sprites_have_zero_white_sticker_border_and_clean_holes(self) -> None:
        sprites = sorted((ROOT / "assets" / "sprites" / "m12").glob("*/*.png"))
        self.assertGreaterEqual(len(sprites), 22)

        for sp in sprites:
            with Image.open(sp) as im:
                arr = np.array(im.convert("RGBA"))
            h, w = arr.shape[:2]
            # 1) All 4 corners must be transparent
            for cy, cx in ((0, 0), (0, w - 1), (h - 1, 0), (h - 1, w - 1)):
                self.assertEqual(int(arr[cy, cx, 3]), 0, f"{sp.name} corner ({cx},{cy}) not transparent")

            # 2) Outer 2px rim of silhouette must NOT be a bright warm-white sticker border
            # (Old sticker PNGs had >85% bright-white rim; white-shirt back poses sit around ~10%)
            fg = arr[:, :, 3] > 180
            rim = diecut.within_distance_to_false(fg, 2.0)
            r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
            sat = np.maximum(np.maximum(r, g), b).astype(np.int16) - np.minimum(np.minimum(r, g), b).astype(np.int16)
            bright_rim = rim & (r >= 242) & (g >= 238) & (b >= 230) & (sat <= 16)
            rim_white_ratio = float(bright_rim.sum()) / float(max(1, rim.sum()))
            self.assertLess(
                rim_white_ratio,
                0.15,
                f"{sp.relative_to(ROOT)} still has bright white sticker halo ({rim_white_ratio:.1%})",
            )

            # 3) No huge flat pure-white background chunks (>= 2500 px) in mid-torso background gaps
            flat_pure = fg & (r >= 252) & (g >= 250) & (b >= 248) & (sat <= 6)
            lbl, n_c = diecut.connected_components_4(flat_pure)
            for cid in range(1, n_c + 1):
                comp = lbl == cid
                area = int(comp.sum())
                if area >= 2500:
                    ys, _ = np.where(comp)
                    cy_frac = float(ys.mean()) / float(max(1, h))
                    self.assertFalse(
                        0.32 <= cy_frac <= 0.72,
                        f"{sp.relative_to(ROOT)} has large flat-white interior chunk ({area}px at y={cy_frac:.2f})",
                    )

        # Verify may/smirk.png white socks stayed intact (opaque pixels in y=0.80..0.90)
        may_smirk = ROOT / "assets" / "sprites" / "m12" / "may" / "smirk.png"
        with Image.open(may_smirk) as im_may:
            arr_m = np.array(im_may.convert("RGBA"))
        hm, wm = arr_m.shape[:2]
        sock_band = arr_m[int(hm * 0.80) : int(hm * 0.90), :, :]
        sock_white = (sock_band[:, :, 3] > 200) & (sock_band[:, :, 0] > 220) & (sock_band[:, :, 1] > 220) & (sock_band[:, :, 2] > 220)
        self.assertGreater(int(sock_white.sum()), 1200, "may/smirk.png white socks should remain solid")

    def test_clean_borderless_cutout_rgba_removes_exterior_halo_and_interior_hole(self) -> None:
        # Build synthetic character silhouette with white exterior halo and enclosed flat white hole
        im = Image.new("RGBA", (200, 300), (252, 248, 240, 255))
        dr = ImageDraw.Draw(im)
        # Dark blue body outline + fill
        dr.rounded_rectangle((40, 40, 160, 260), radius=24, fill=(45, 72, 128, 255), outline=(22, 24, 34, 255), width=6)
        # Enclosed pure-white background hole between torso and arm (cy ~ 0.50)
        dr.rectangle((65, 130, 95, 175), fill=(255, 255, 255, 255))

        cleaned = diecut.clean_borderless_cutout_rgba(im, use_rembg=False)
        arr = np.array(cleaned)
        # Corners transparent
        self.assertEqual(int(arr[0, 0, 3]), 0)
        # Interior hole removed (alpha == 0 around center-left hole)
        ch, cw = arr.shape[:2]
        hole_region = arr[int(ch * 0.42) : int(ch * 0.58), int(cw * 0.22) : int(cw * 0.42), 3]
        self.assertGreater(int((hole_region == 0).sum()), 200)


class TestMode12EncodeDeliveryPropsAndThumbnail(unittest.TestCase):
    def test_ffmpeg_encode_preset_targets_under_36mb(self) -> None:
        cmd = sr12.build_chapter_ffmpeg_cmd(Path("audio.wav"), Path("out.mp4"), fps=15)
        joined = " ".join(cmd)
        self.assertIn("-c:v libx264", joined)
        self.assertIn("-crf 24", joined)
        self.assertIn("-preset veryfast", joined)
        self.assertIn("-maxrate 1400k", joined)
        self.assertIn("-bufsize 2800k", joined)
        self.assertIn("-pix_fmt yuv420p", joined)
        self.assertIn("-movflags +faststart", joined)

    def test_delivery_thresholds_and_telegram_video_plus_drive_link(self) -> None:
        import requests

        self.assertLessEqual(dlv12.MAX_GAS_DIRECT_MB, 36.0)
        self.assertLessEqual(dlv12.MAX_TELEGRAM_VIDEO_BYTES, 49 * 1024 * 1024)
        self.assertIn("mode12_30_tgat_tpat_a_level.mp4", dlv12.OBSOLETE_MODE12_PREVIEWS)

        sent_calls = []

        class _FakeResp:
            status_code = 200
            text = '{"ok": true}'

            def json(self):
                return {"ok": True}

        def _fake_post(url, data=None, files=None, json=None, timeout=None):
            sent_calls.append({"url": url, "data": data, "files": list((files or {}).keys()), "json": json})
            return _FakeResp()

        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "ep01.mp4"
            mp4.write_bytes(b"\x00" * 60_000)
            thumb = Path(td) / "ep01.jpg"
            thumb.write_bytes(b"\xff\xd8\xff\xd9")

            caption = "Day 1/30: เริ่มใหม่\nDrive MP4: https://drive.google.com/file/d/VIDEO123/view"
            with mock.patch.dict(
                "os.environ",
                {"TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_CHAT_ID": "-100999", "TELEGRAM_TOPIC_12": "12"},
                clear=False,
            ), mock.patch.object(dlv12, "ffprobe_video_meta", return_value=(1920, 1080, 200)), \
               mock.patch.object(dlv12, "_prepare_tg_video_thumb", return_value=None), \
               mock.patch.object(requests, "post", side_effect=_fake_post):
                ok = dlv12.send_telegram_mode12_notification(
                    caption=caption,
                    thumb_jpg=thumb,
                    video_mp4=mp4,
                )
            self.assertTrue(ok)
            self.assertEqual(len(sent_calls), 1)
            self.assertIn("/sendVideo", sent_calls[0]["url"])
            self.assertIn("video", sent_calls[0]["files"])
            self.assertIn("https://drive.google.com/file/d/VIDEO123/view", sent_calls[0]["data"]["caption"])

    def test_prop_closeup_card_text_is_dynamic_per_shot(self) -> None:
        shots = [
            {
                "shot_id": "ch01_s02",
                "template": "prop_closeup",
                "prop_id": "wall_calendar_30",
                "narration": "ปฏิทินแขวนผนังตัวเลขสีแดง เหลืออีกสามสิบวันก่อนสอบทีแกต",
                "lines": [{"speaker": "pete", "text": "ปฏิทินแดงเถือก เหลืออีก 30 วัน!"}],
            },
            {
                "shot_id": "ch02_s04",
                "template": "prop_closeup",
                "prop_id": "exam_paper_red",
                "narration": "ข้อสอบเก่ากางเต็มโต๊ะ คะแนนรอบแรกยังไม่ผ่านเกณฑ์เลย",
                "lines": [{"speaker": "pete", "text": "เปิดดูคะแนนสอบเก่าแล้วใจสั่น"}],
            },
            {
                "shot_id": "ch03_s02",
                "template": "prop_closeup",
                "prop_id": "study_planner",
                "narration": "พีทเขียนตารางอ่านหนังสือใหม่ แบ่งเวลาติวแคลคูลัสกับชีตสรุป",
                "lines": [{"speaker": "pete", "text": "จัดตารางอ่านหนังสือใหม่วันนี้เลย"}],
            },
        ]
        captions = [sr12.derive_dynamic_prop_caption(s) for s in shots]
        headlines = [c["headline"] for c in captions]
        sublines = [c["subline"] for c in captions]
        self.assertEqual(len(set(headlines)), 3, f"Expected 3 distinct dynamic prop headlines, got {captions}")
        self.assertEqual(len(set(sublines)), 3, f"Expected 3 distinct dynamic prop sublines, got {captions}")
        self.assertNotEqual(headlines[1], "เหลืออีก 30 วัน")
        self.assertNotEqual(headlines[2], "เหลืออีก 30 วัน")

    def test_thumbnail_headline_preserves_slash_in_day_1_30(self) -> None:
        hl = sr12.derive_thumbnail_headline("Day 1/30: ตื่นมาในห้องสอบจำลอง ก่อนวันจริงสามสิบวัน")
        self.assertIn("Day 1/30", hl)
        self.assertNotIn("Day 1 30", hl)


class TestMode06LayoutSpeakerAndSubtitles(unittest.TestCase):
    def test_mode06_card_overlap_numbering_goldbar_and_luangphi_label(self) -> None:
        html = dhe.build_hyperframes_html(
            {"title": "ทำไมใจเรายังไม่สงบ", "sutta_ref": "โกธนาสูตร"},
            [
                {
                    "id": 1,
                    "start": 0.0,
                    "dur": 4.5,
                    "mood": "calm",
                    "speaker": "nen",
                    "speaker_name": "เณรน้อย",
                    "hero_quote": "",
                    "shots": ["./assets/bg_01.png"],
                    "subtitles": [{"s": 0.1, "e": 4.3, "text": "หลวงพี่ครับ ทำไมคนเราชอบโกรธซ้ำๆ ครับ"}],
                },
                {
                    "id": 2,
                    "start": 4.5,
                    "dur": 5.5,
                    "mood": "teach",
                    "speaker": "dharma",
                    "speaker_name": "พี่ธรรม",
                    "hero_quote": "ศักดิ์สิทธิ์ที่การกระทำ",
                    "caption_pop": "3 วิธีวางใจให้เย็นลง",
                    "bullet_card": [
                        "1. เลิกนั่งรอให้คนอื่นเปลี่ยน",
                        "2. รู้ทันลมหายใจก่อนโต้ตอบ",
                        "ข้อ 3: ปล่อยวางเรื่องที่คุมไม่ได้",
                    ],
                    "shots": ["./assets/bg_02.png"],
                    "subtitles": [{"s": 0.1, "e": 5.2, "text": "ลองฝึกดูนะโยม"}],
                },
            ],
            total_dur=10.0,
            mode_key="WALK_NEN_DHARMA",
            has_local_fonts=False,
        )
        # 1) Speaker pill renamed to หลวงพี่ธรรม (not lay พี่ธรรม)
        self.assertIn("หลวงพี่ธรรม", html)
        self.assertNotIn('"speaker_name": "พี่ธรรม"', html)
        # 2) Duplicate manual numbering stripped (no "1. เลิกนั่งรอ" or "2. รู้ทัน" or "ข้อ 3:")
        self.assertIn("เลิกนั่งรอให้คนอื่นเปลี่ยน", html)
        self.assertNotIn("1. เลิกนั่งรอ", html)
        self.assertNotIn("2. รู้ทัน", html)
        self.assertNotIn("ข้อ 3:", html)
        # 3) Competing hero_quote cleared when bullet_card present & #opening-title cleared before card
        self.assertNotIn("ศักดิ์สิทธิ์ที่การกระทำ", html)
        self.assertIn('tl.to("#opening-title", { autoAlpha: 0', html)
        self.assertIn("if (!hasBulletCard && sc.hero_quote", html)
        # 4) #walk-fg-bar constrained to safe-zone width (left: 32px; right: 104px)
        self.assertRegex(html, r"#walk-fg-bar\s*\{[^}]*left:\s*32px;[^}]*right:\s*104px;")
        self.assertRegex(html, r"body\.walk-mode\s+#walk-fg-bar\s*\{[^}]*left:\s*32px\s*!important;[^}]*right:\s*104px\s*!important;")

    def test_mode06_monk_speech_enforces_luangphi_and_nayom_while_keeping_nen_khrap(self) -> None:
        script = {
            "story_mode": "WALK_NEN_DHARMA",
            "scenes": [
                {"id": 1, "speaker": "nen", "speaker_name": "เณรน้อย", "text": "พี่ธรรมครับ ทำไมคนเราชอบยึดติดครับ"},
                {"id": 2, "speaker": "dharma", "speaker_name": "พี่ธรรม", "text": "เพราะเรามัวแต่กำถ่านไฟไว้ในมือครับ"},
                {"id": 3, "speaker": "dharma", "speaker_name": "พี่ธรรม", "text": "ลองวางลงดูสักนิด ใจจะเบาขึ้นเยอะนะครับ"},
            ],
        }
        out = dhe_core.enforce_mode06_monk_speech(script, "WALK_NEN_DHARMA")
        self.assertEqual(out["scenes"][0]["speaker_name"], "เณรน้อย")
        self.assertIn("หลวงพี่", out["scenes"][0]["text"])
        self.assertIn("ครับ", out["scenes"][0]["text"])
        self.assertEqual(out["scenes"][1]["speaker_name"], "หลวงพี่ธรรม")
        self.assertNotIn("ครับ", out["scenes"][1]["text"])
        self.assertIn("นะโยม", out["scenes"][1]["text"])
        self.assertEqual(out["scenes"][2]["speaker_name"], "หลวงพี่ธรรม")
        self.assertTrue(out["scenes"][2]["text"].endswith("นะโยม"))
        self.assertNotIn("ครับ", out["scenes"][2]["text"])

    def test_shared_thai_orphan_word_subtitle_split_guard(self) -> None:
        for orphan in ttn.THAI_SUBTITLE_ORPHAN_ENDINGS:
            raw_chunks = [f"วันนี้พีทตั้งใจอ่านหนังสือ {orphan}", "สอบติดคณะในฝันให้ได้"]
            fixed = ttn.rebalance_thai_subtitle_orphans(raw_chunks, max_chars=44)
            self.assertGreaterEqual(len(fixed), 1)
            for non_final in fixed[:-1]:
                self.assertIsNone(
                    ttn.ends_with_thai_orphan_word(non_final),
                    f"Non-final chunk still ends with orphan '{orphan}': {fixed}",
                )

        # Verify Mode 12 splitter & Modes 05/07 splitter never leave hanging connectors on non-final chunks
        tricky = (
            "พีทมองปฏิทินบนผนังแล้วรู้สึกว่าทุกอย่างมันกำลังจะ "
            "เปลี่ยนไปตั้งแต่วันนี้และเขาจะไม่ยอมแพ้กับข้อสอบอีกต่อไป"
        )
        m12_lines = sw12.split_thai_subtitle_lines(tricky, max_chars=40)
        self.assertGreaterEqual(len(m12_lines), 2)
        for non_final in m12_lines[:-1]:
            self.assertIsNone(ttn.ends_with_thai_orphan_word(non_final), f"Mode 12 orphan in {m12_lines}")

        m07_pages = asd.split_thai_subtitle_pages(tricky, max_chars=42)
        self.assertGreaterEqual(len(m07_pages), 2)
        for non_final in m07_pages[:-1]:
            self.assertIsNone(ttn.ends_with_thai_orphan_word(non_final), f"Mode 07 orphan in {m07_pages}")


class TestWatermarkVisibility(unittest.TestCase):
    def test_broadcast_watermarks_borderless_no_dark_pill_across_active_modes(self) -> None:
        cfg = json.loads((ROOT / "assets" / "watermarks" / "config.json").read_text(encoding="utf-8"))
        for mode_code in ("01", "02", "03", "12", "92"):
            self.assertAlmostEqual(cfg[mode_code]["opacity"], 0.72, places=2)
            self.assertEqual(cfg[mode_code]["scale_width"], 260)
            self.assertFalse(cfg[mode_code].get("pill_bg"))
        for mode_code in ("05", "06", "07", "09", "10", "11"):
            self.assertAlmostEqual(cfg[mode_code]["opacity"], 0.72, places=2)
            self.assertEqual(cfg[mode_code]["scale_width"], 240)
            self.assertFalse(cfg[mode_code].get("pill_bg"))
        # Mode 04 untouched
        self.assertAlmostEqual(cfg["04"]["opacity"], 0.22, places=2)

        # Mode 12 template.html uses borderless transparent broadcast styling (NO dark pill box)
        tpl = (ROOT / "engine" / "cutout_drama" / "template.html").read_text(encoding="utf-8")
        self.assertIn("background: transparent;", tpl)
        self.assertIn("wm-logo-img", tpl)
        self.assertIn("right: 48px;", tpl)
        self.assertIn("top: 40px;", tpl)
        self.assertNotIn("background: rgba(0, 0, 0, 0.38);", tpl)

        # Mode 12 payload loads 12.png broadcast PNG data URI
        wm12 = sr12._load_mode12_watermark_payload()
        self.assertTrue(wm12["has_logo"])
        self.assertTrue(wm12["logo_data_uri"].startswith("data:image/png;base64,"))
        self.assertEqual(wm12["scale_width"], 260)


class TestGoldStandardAllModesAndGlobalDelivery(unittest.TestCase):
    def test_mode06_temple_bg_filter_blocks_bedroom_convenience_office_classroom_night(self) -> None:
        for bad in (
            "bg_bedroom_night.jpg",
            "bg_convenience_store_night.jpg",
            "bg_office_day.jpg",
            "bg_living_room_night.jpg",
            "bg_classroom_day.jpg",
            "bg_cafe_night.png",
        ):
            self.assertFalse(dhe.is_mode06_temple_bg_name(bad), f"Mode 06 must reject non-temple bg {bad}")

        for good in (
            "bg_temple_morning.jpg",
            "wat_courtyard_gold.png",
            "bodhi_garden_path.jpg",
            "lotus_sala_park.png",
            "calm_street_day.jpg",
        ):
            self.assertTrue(dhe.is_mode06_temple_bg_name(good), f"Mode 06 should allow temple/nature bg {good}")

    def test_global_thai_orphan_word_guard_across_modes_01_05_09_10_11(self) -> None:
        import dharma_pure_60s_engine as dp60
        import thai_mv_director as tmd
        import ton_freestyle_talk_engine as ton_eng
        import tripitaka_audiobook_engine as ab

        with mock.patch.dict(
            sys.modules,
            {"edge_tts": mock.MagicMock(), "gtts": mock.MagicMock(), "tts_pipeline": mock.MagicMock()},
        ):
            import render_from_sheet as rfs

        sample = (
            "วันนี้ลูกถามแม่ว่าทำไมใจคนเรากำลังจะ"
            "เปลี่ยนไปเมื่อเจอคำพูดที่แรงเกินไปและไม่ยอมปล่อยวาง"
        )
        # Mode 01 / 02 / 03 (_split_sub_cues + _format_sub_two_lines)
        cues_01 = ab._split_sub_cues(sample, 34, dp60)
        self.assertGreaterEqual(len(cues_01), 2)
        for non_final in cues_01[:-1]:
            self.assertIsNone(ttn.ends_with_thai_orphan_word(non_final), f"Mode 01 orphan cue: {cues_01}")

        two_ln_html = ab._format_sub_two_lines("ใจที่สงบกำลังจะเปลี่ยนชีวิตของเราให้ดีขึ้นมาก", True, dp60)
        ln_matches = re.findall(r'<span class="ln">(.*?)</span>', two_ln_html)
        if len(ln_matches) >= 2:
            self.assertIsNone(ttn.ends_with_thai_orphan_word(ln_matches[0]), f"Mode 01 2-line orphan: {ln_matches}")

        # Mode 05
        cues_05 = ton_eng._split_sub_cues(sample, 0.0, 6.0)
        self.assertGreaterEqual(len(cues_05), 1)
        all_lines_05 = [ln for c in cues_05 for ln in c["html"].split("<br/>") if ln.strip()]
        for non_final in all_lines_05[:-1]:
            self.assertIsNone(ttn.ends_with_thai_orphan_word(non_final), f"Mode 05 orphan line: {all_lines_05}")

        # Mode 09 (<wbr> must not immediately follow standalone orphan connectors like กำลังจะ / และ / ที่)
        html_09 = rfs.format_subtitle_html("เขากำลังจะเดินไปที่หน้าต่างและมองฟ้า", "", {"karaoke_style": "none"})
        for bad_break in ("กำลังจะ<wbr>", "และ<wbr>", "ที่<wbr>"):
            self.assertNotIn(bad_break, html_09, f"Mode 09 inserted <wbr> after orphan in {html_09!r}")

        # Mode 10
        parts_10 = dp60._split_text_for_shots(sample, 3)
        for non_final in parts_10[:-1]:
            self.assertIsNone(ttn.ends_with_thai_orphan_word(non_final), f"Mode 10 orphan shot: {parts_10}")

        # Mode 11
        lyric_cues_11 = tmd.wrap_thai_lyric_lines(sample, max_chars=20, max_lines=2)
        lyric_lines_11 = [ln for c in lyric_cues_11 for ln in c.split("\n") if ln.strip()]
        for non_final in lyric_lines_11[:-1]:
            self.assertIsNone(ttn.ends_with_thai_orphan_word(non_final), f"Mode 11 orphan line: {lyric_lines_11}")

    def test_global_ensure_deliverable_mp4_size_and_telegram_413_retry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            # 1) Small file under limit -> returns untouched with zero ffmpeg calls
            small = td_p / "small.mp4"
            small.write_bytes(b"\x00" * 1024)
            with mock.patch.object(smc.subprocess, "run") as m_run:
                res_small = smc.ensure_deliverable_mp4_size(small, max_mb=35.0)
            self.assertEqual(res_small, small)
            self.assertEqual(m_run.call_count, 0)

            # 2) Simulated oversized 15-min video (> 46 MB) -> duration-aware 720p bitrate cap <= 46 MB
            big = td_p / "big_15min.mp4"
            big.write_bytes(b"\x00" * (48 * 1024 * 1024))
            captured_cmds = []

            def _fake_ffmpeg(cmd, **kwargs):
                captured_cmds.append(cmd)
                out_file = Path(cmd[-1])
                out_file.write_bytes(b"\x00" * (30 * 1024 * 1024))
                return mock.MagicMock(returncode=0, stdout="", stderr="")

            with mock.patch.object(smc, "ffprobe_video_meta", return_value=(1920, 1080, 900)), \
                 mock.patch.object(smc.subprocess, "run", side_effect=_fake_ffmpeg):
                comp = smc.ensure_deliverable_mp4_size(big, max_mb=46.0, allow_720p_fallback=True)
            self.assertNotEqual(comp, big)
            self.assertLessEqual(comp.stat().st_size, 46 * 1024 * 1024)
            self.assertEqual(len(captured_cmds), 1)
            joined = " ".join(captured_cmds[0])
            self.assertIn("1280:720", joined)
            self.assertIn("-movflags +faststart", joined)
            self.assertIn("-pix_fmt yuv420p", joined)

            # 3) send_telegram_video handles HTTP 413 by auto-compacting and succeeding on retry
            resp_413 = mock.MagicMock(status_code=413, text="Request Entity Too Large")
            resp_200 = mock.MagicMock(status_code=200, text='{"ok": true}')
            resp_200.json.return_value = {"ok": True, "result": {"video": {"width": 1280, "height": 720, "duration": 900}}}
            post_calls = []

            def _fake_tg_post(url, data=None, files=None, timeout=None):
                post_calls.append({"url": url, "caption": (data or {}).get("caption", "")})
                return resp_413 if len(post_calls) == 1 else resp_200

            cap_with_drive = "ตอนที่ 1\n☁️ Drive MP4: https://drive.google.com/file/d/ABC123/view"
            with mock.patch.object(smc, "ffprobe_video_meta", return_value=(1920, 1080, 900)), \
                 mock.patch.object(smc, "compress_for_telegram", return_value=small), \
                 mock.patch.object(smc, "ensure_deliverable_mp4_size", return_value=small) as m_ens, \
                 mock.patch.object(smc, "make_tg_thumbnail", return_value=None), \
                 mock.patch.object(smc.requests, "post", side_effect=_fake_tg_post):
                ok = smc.send_telegram_video(small, cap_with_drive, "123:tok", "-1001")
            self.assertTrue(ok)
            self.assertEqual(len(post_calls), 2)
            self.assertIn("https://drive.google.com/file/d/ABC123/view", post_calls[-1]["caption"])
            m_ens.assert_called_once()

    def test_mode12_s01_day02_queue_and_jet_borderless_autocast_ready(self) -> None:
        import auto_cast_builder as acb
        from engine.cutout_drama import story_queue as sq

        rows = [
            {"EP_ID": "S01_DAY01", "Status": "RENDERED", "Topic": "Day 1/30"},
            {"EP_ID": "S01_DAY02", "Status": "SCRIPT_READY", "Topic": "Day 2/30"},
        ]
        found = sq.find_story_row(rows, episode_id="S01_DAY02")
        self.assertIsNotNone(found)
        self.assertEqual(found["EP_ID"], "S01_DAY02")

        # Auto-cast builds borderless cutout for new character `jet` under free image flow (no white sticker border)
        jet_spec = {
            "id": "jet",
            "name": "เจต",
            "gender": "male",
            "visual_prompt": "sharp Thai male high school rival wearing navy blazer",
            "emotions": ["neutral"],
        }
        import io as _io

        syn = Image.new("RGBA", (240, 320), (255, 255, 255, 255))
        ImageDraw.Draw(syn).rounded_rectangle((50, 40, 190, 290), radius=24, fill=(40, 60, 110, 255), outline=(18, 20, 28, 255), width=6)
        buf = _io.BytesIO()
        syn.save(buf, format="PNG")
        raw_bytes = buf.getvalue()

        with tempfile.TemporaryDirectory() as td:
            res = acb.auto_generate_and_cutout_character(
                jet_spec,
                mode="12",
                asset_root=Path(td),
                bank_files=[],
                upload_to_bank=False,
                flux_generator=lambda prompt, w, h: raw_bytes,
            )
            self.assertEqual(res["id"], "jet")
            self.assertEqual(res["voice"]["gender"], "male")
            self.assertIn("neutral", res["emotions"])
            out_png = Path(res["emotions"]["neutral"])
            self.assertTrue(out_png.is_file())
            with Image.open(out_png) as im_out:
                self.assertEqual(im_out.getpixel((0, 0))[3], 0)


class TestCI97AndMode12Run11Fixes(unittest.TestCase):
    def test_diecut_clean_borderless_works_without_scipy(self) -> None:
        im = Image.new("RGBA", (200, 300), (252, 248, 240, 255))
        dr = ImageDraw.Draw(im)
        dr.rounded_rectangle((40, 40, 160, 260), radius=24, fill=(45, 72, 128, 255), outline=(22, 24, 34, 255), width=6)
        dr.rectangle((65, 130, 95, 175), fill=(255, 255, 255, 255))

        with mock.patch.dict(sys.modules, {"scipy": None, "scipy.ndimage": None}):
            cleaned = diecut.clean_borderless_cutout_rgba(im, use_rembg=False)
            arr = np.array(cleaned)
            self.assertEqual(int(arr[0, 0, 3]), 0)
            ch, cw = arr.shape[:2]
            hole_region = arr[int(ch * 0.42) : int(ch * 0.58), int(cw * 0.22) : int(cw * 0.42), 3]
            self.assertGreater(int((hole_region == 0).sum()), 200)
            rim = diecut.within_distance_to_false(arr[:, :, 3] > 180, 2.0)
            self.assertGreater(int(rim.sum()), 100)
            lbl, n_c = diecut.connected_components_4(arr[:, :, 3] > 180)
            self.assertGreaterEqual(n_c, 1)
            self.assertEqual(lbl.shape, arr.shape[:2])

    def test_f0_estimator_rejects_male_octave_doubling_and_preserves_female(self) -> None:
        import math as _math
        import wave as _wave
        import audiobook_qc_agent as qc

        def _write_wav(p: Path, sig: np.ndarray, sr: int = 48000) -> None:
            pcm = (np.clip(sig * 0.30, -0.95, 0.95) * 32767.0).astype("<i2")
            with _wave.open(str(p), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(pcm.tobytes())

        sr = 48000
        t = np.linspace(0.0, 2.0, sr * 2, dtype=np.float32)
        # Male 128.5 Hz with dominant 2nd harmonic (257.0 Hz) — classic octave-doubling trap!
        male_2h = (
            0.35 * np.sin(2.0 * _math.pi * 128.5 * t)
            + 1.00 * np.sin(2.0 * _math.pi * 257.0 * t)
            + 0.25 * np.sin(2.0 * _math.pi * 385.5 * t)
        )
        # Genuine female 220 Hz voice (must NOT be falsely halved to 110 Hz)
        female_true = (
            0.65 * np.sin(2.0 * _math.pi * 220.0 * t)
            + 0.25 * np.sin(2.0 * _math.pi * 440.0 * t)
            + 0.10 * np.sin(2.0 * _math.pi * 660.0 * t)
        )
        with tempfile.TemporaryDirectory() as td:
            p_m = Path(td) / "male_2h.wav"
            p_f = Path(td) / "female_220.wav"
            _write_wav(p_m, male_2h, sr=sr)
            _write_wav(p_f, female_true, sr=sr)

            f0_m = qc.estimate_median_f0_hz(p_m, expected_gender="male")
            f0_f = qc.estimate_median_f0_hz(p_f, expected_gender="male")
            self.assertAlmostEqual(f0_m, 128.5, delta=4.0)
            self.assertAlmostEqual(f0_f, 220.0, delta=4.0)

    def test_mode12_pete_teen_ceiling_185hz_and_two_grounded_male_retries(self) -> None:
        import math as _math
        import shutil as _shutil
        import wave as _wave

        sr = am12.SAMPLE_RATE
        t = np.linspace(0.0, 1.8, int(sr * 1.8), dtype=np.float32)
        teen_174 = (0.3 * np.sin(2.0 * _math.pi * 174.0 * t)).astype(np.float32)
        high_220 = (0.3 * np.sin(2.0 * _math.pi * 220.0 * t)).astype(np.float32)
        deep_122 = (0.3 * np.sin(2.0 * _math.pi * 122.0 * t)).astype(np.float32)

        def fake_postproc(raw_src: Path, out_wav: Path, **kw):
            _shutil.copyfile(raw_src, out_wav)
            with _wave.open(str(out_wav), "rb") as wf:
                arr = np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
            return arr, len(arr) / float(sr)

        # 1) Excited teen-male `pete` at 174 Hz PASSES immediately on attempt 1 (ceiling 185 Hz)
        with tempfile.TemporaryDirectory() as td:
            out1 = Path(td) / "pete_174.wav"
            with (
                mock.patch.object(am12, "_synthesize_gemini_tts_shot", return_value=(teen_174, f"gemini_tts:{am12.GEMINI_TTS_MODEL}")) as m_gem,
                mock.patch.object(am12, "_postprocess_mode12_tts_wav", side_effect=fake_postproc),
            ):
                _, dur, eng = am12.synthesize_shot_voice(
                    "เห้ย ไม่จริงน่า นี่มันย้อนเวลากลับมาจริงๆ เหรอ",
                    speaker="pete",
                    out_wav=out1,
                    allow_offline_fallback=False,
                    allow_edge_fallback=False,
                    line_type="dialogue",
                )
            self.assertGreater(dur, 1.0)
            self.assertEqual(eng, f"gemini_tts:{am12.GEMINI_TTS_MODEL}")
            self.assertEqual(m_gem.call_count, 1)

        # 2) If Attempt 1 (Puck) and Retry 1 (Charon) both fail pitch, Retry 2 (Orus @ speed=1.0) rescues without RuntimeError
        voices_seen: list[str | None] = []
        speeds_seen: list[float] = []

        def fake_gem_two_retries(clean_text: str, **kwargs):
            vo = kwargs.get("voice_override")
            voices_seen.append(vo)
            if vo == "Orus":
                return deep_122, f"gemini_tts:{am12.GEMINI_TTS_MODEL}"
            return high_220, f"gemini_tts:{am12.GEMINI_TTS_MODEL}"

        def fake_postproc_track(raw_src: Path, out_wav: Path, **kw):
            speeds_seen.append(float(kw.get("speed", 1.08)))
            return fake_postproc(raw_src, out_wav, **kw)

        with tempfile.TemporaryDirectory() as td:
            out2 = Path(td) / "pete_2retry.wav"
            with (
                mock.patch.object(am12, "_synthesize_gemini_tts_shot", side_effect=fake_gem_two_retries),
                mock.patch.object(am12, "_postprocess_mode12_tts_wav", side_effect=fake_postproc_track),
            ):
                _, dur2, eng2 = am12.synthesize_shot_voice(
                    "เราต้องรอดไปด้วยกันให้ได้",
                    speaker="pete",
                    out_wav=out2,
                    allow_offline_fallback=False,
                    allow_edge_fallback=False,
                    line_type="dialogue",
                )
            self.assertGreater(dur2, 1.0)
            self.assertEqual(eng2, f"gemini_tts:{am12.GEMINI_TTS_MODEL}")
            self.assertEqual(voices_seen, [None, "Charon", "Orus"])
            self.assertEqual(speeds_seen, [1.08, 1.0, 1.0])

    def test_mode12_explicit_episode_id_refuses_storywriter_fallback_and_matches_drive_variants(self) -> None:
        from engine.cutout_drama import run_mode12 as rm12
        from engine.cutout_drama import story_queue as sq

        # 1) Flexible Drive filename matching for S01_DAY02 variants
        drive_files = [
            {"id": "f1", "name": "S01_DAY01_script.md"},
            {"id": "f2", "name": "S01_DAY02_Day2_Rival_script.md"},
            {"id": "f3", "name": "story_queue.json"},
        ]
        hit = sq._match_episode_script_file(drive_files, "S01_DAY02")
        self.assertIsNotNone(hit)
        self.assertEqual(hit["id"], "f2")

        # 2) Case-insensitive ### Shot header detection
        self.assertTrue(sq._has_shot_headers("# Day 2\n## Chapter 1: Test\n### Shot [id=ch01_s01 | bg=classroom_day]\n"))

        # 3) Explicit episode_id MUST raise RuntimeError instead of silently running StoryWriter
        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch.object(rm12, "fetch_next_ready_story", return_value=None),
                mock.patch.object(rm12, "generate_story_bible") as m_gen,
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    rm12.run_pipeline(
                        mode="auto_full",
                        output_dir=td,
                        deliver=False,
                        use_queue=True,
                        episode_id="S01_DAY02",
                    )
                self.assertIn("S01_DAY02", str(ctx.exception))
                m_gen.assert_not_called()

    def test_mode12_parser_resilient_backgrounds_recurring_cast_and_emotions(self) -> None:
        from engine.cutout_drama import run_mode12 as rm12
        import auto_cast_builder as acb

        manifest = sw12.load_manifest()
        sample_md = """# Day 2/30: สอบย่อยสายฟ้าแลบและคู่แข่งตัวท็อปห้องคิง
- target_minutes: `8`

## Chapter 1: เปิดฉากที่คาเฟ่ [bgm=tense_clock]

### SHOT [id=ch01_s01 | template=two_shot_dialogue | bg=cafe_day | speaker=jet | chars=pete:determined@left,jet:smug@right | props=countdown_calendar,unknown_gadget | bgm=tense_clock | sfx=school_bell]
[narrator|narration|serious] บ่ายวันนั้นผมกับเจ็ตเจอกันที่คาเฟ่หน้าโรงเรียน
[jet|dialogue|smug] เด็กห้องบ๊วยอย่างนายจะสู้ห้องคิงได้เหรอ
[pete|dialogue|galaxy_brain_hyper] คอยดูคะแนนสอบรอบนี้แล้วกัน

### SHOT [id=ch01_s02 | template=two_shot_dialogue | bg=bg_cafe_day | speaker=tutor_nat | chars=tutor_nat:confident@left,bank:nervous@right | props= | bgm=study_focus | sfx=none]
[tutor_nat|dialogue|confident] ลองดูสูตรลัดข้อนี้สิ
[bank|dialogue|nervous] เฮ้ย พีท จริงดิ เร็วขนาดนั้นเลยเหรอ

### SHOT [id=ch01_s03 | template=group_classroom_pan | bg=canteen_day | speaker=shadow_extra_f | chars=shadow_extra_m:whisper@left,shadow_extra_f:surprised@right,shadow_crowd:excited@center | props= | bgm=warm_nostalgic | sfx=none]
[shadow_extra_f|dialogue|surprised] นั่นมันพีทห้องสองนี่หว่า
[shadow_crowd|dialogue|excited] โห ทำคะแนนเต็มเลยเหรอ

### SHOT [id=ch01_s04 | template=spotlight_monologue | bg=meeting_room | speaker=mentor_lin | chars=mentor_lin:totally_unknown_mood@center | props= | bgm=emotional_piano | sfx=none]
[mentor_lin|dialogue|totally_unknown_mood] ทุกอย่างเพิ่งเริ่มต้นเท่านั้น
"""
        bible = sw12.parse_script_markdown(sample_md, manifest=manifest)
        self.assertEqual(sw12.validate_story_bible(bible, manifest), [])
        shots = bible["chapters"][0]["shots"]
        self.assertEqual(len(shots), 4)

        # 1) cafe_day & bg_cafe_day normalize cleanly to cafe_day; unlisted BGs map deterministically without error
        self.assertEqual(shots[0]["bg"], "cafe_day")
        self.assertEqual(shots[1]["bg"], "cafe_day")
        self.assertEqual(shots[2]["bg"], "cafe_day")  # canteen_day -> cafe_day
        self.assertEqual(shots[3]["bg"], "office_day")  # meeting_room -> office_day
        self.assertEqual(shots[0]["props"], ["countdown_calendar"])

        # 2) Recurring & extra characters preserved as dialogue speakers (NOT downgraded to narrator)
        line_speakers = {ln["speaker"] for sh in shots for ln in sh["lines"] if ln["type"] == "dialogue"}
        for expected_spk in ("jet", "pete", "tutor_nat", "bank", "shadow_extra_f", "shadow_crowd", "mentor_lin"):
            self.assertIn(expected_spk, line_speakers)

        cast_by_id = {c["id"]: c for c in bible.get("cast", [])}
        for cid in ("jet", "tutor_nat", "bank", "shadow_extra_m", "shadow_extra_f", "shadow_crowd", "mentor_lin"):
            self.assertIn(cid, cast_by_id)
        self.assertEqual(cast_by_id["shadow_extra_f"]["gender"], "female")
        self.assertEqual(cast_by_id["jet"]["gender"], "male")

        # 3) Emotion aliasing: smug->smirk, confident->determined, nervous->worried, unknown->neutral
        self.assertEqual(shots[0]["characters"][1]["emotion"], "smirk")
        self.assertEqual(shots[0]["lines"][2]["emotion"], "neutral")
        self.assertEqual(shots[1]["characters"][0]["emotion"], "determined")
        self.assertEqual(shots[1]["characters"][1]["emotion"], "worried")
        self.assertEqual(shots[3]["characters"][0]["emotion"], "neutral")

        # 4) Round-trip markdown preserves recurring speakers cleanly
        md_roundtrip = sw12.story_bible_to_markdown(bible)
        self.assertIn("[jet|dialogue|", md_roundtrip)
        self.assertIn("[tutor_nat|dialogue|", md_roundtrip)
        self.assertIn("[bank|dialogue|", md_roundtrip)

        # 5) Drive 03_characters naming matcher supports m12_<cid>_<expr>, <cid>_<expr>, and <cid>.png
        bank_by_name = {
            "m12_jet_smirk.png": {"id": "f_jet_smirk", "name": "m12_jet_smirk.png"},
            "tutor_nat_neutral.png": {"id": "f_nat", "name": "tutor_nat_neutral.png"},
            "bank.png": {"id": "f_bank", "name": "bank.png"},
        }
        self.assertEqual(acb._find_character_bank_hit(bank_by_name, "m12", "jet", "smirk")["id"], "f_jet_smirk")
        self.assertEqual(acb._find_character_bank_hit(bank_by_name, "m12", "tutor_nat", "determined")["id"], "f_nat")
        self.assertEqual(acb._find_character_bank_hit(bank_by_name, "m12", "bank", "worried")["id"], "f_bank")

        # 6) Drive 02_backgrounds hydration downloads bg_cafe_day.jpg & falls back cleanly offline for unlisted BGs
        with tempfile.TemporaryDirectory() as td:
            td_root = Path(td)
            (td_root / "backgrounds").mkdir(parents=True, exist_ok=True)
            dummy_png = Image.new("RGB", (64, 36), (120, 140, 160))
            local_cls = td_root / "backgrounds" / "classroom_day.png"
            dummy_png.save(local_cls)
            local_cls.write_bytes(local_cls.read_bytes() + b"\x00" * 1200)
            local_manifest = {
                "backgrounds": [{"id": "classroom_day", "path": "backgrounds/classroom_day.png"}],
                "characters": [],
                "props": [],
            }

            def _fake_download(fid: str, dest: Path) -> bool:
                im = Image.new("RGB", (64, 36), (200, 180, 140))
                im.save(dest, format="JPEG")
                dest.write_bytes(dest.read_bytes() + b"\x00" * 1200)
                return True

            import dharma_drive_sync as dds

            with (
                mock.patch.dict("os.environ", {"MODE12_GAS_URL": "https://gas.example/exec"}, clear=False),
                mock.patch.object(
                    dds,
                    "list_visual_bank_images",
                    return_value=[{"id": "fid_cafe", "name": "bg_cafe_day.jpg"}],
                ),
                mock.patch.object(dds, "download_visual_bank_image", side_effect=_fake_download),
            ):
                res_bgs = rm12._ensure_missing_backgrounds(bible, local_manifest, td_root)
            self.assertIn("cafe_day", res_bgs)
            self.assertTrue((td_root / "backgrounds" / "cafe_day.jpg").is_file())
            bg_ids_in_manifest = {b["id"]: b["path"] for b in local_manifest["backgrounds"]}
            self.assertEqual(bg_ids_in_manifest["cafe_day"], "backgrounds/cafe_day.jpg")
            self.assertEqual(bg_ids_in_manifest["office_day"], "backgrounds/classroom_day.png")

    def test_mode12_workflow_ipad_dropdown_yaml_schema_and_input_wiring(self) -> None:
        import yaml
        from engine.cutout_drama import run_mode12 as rm12
        from engine.cutout_drama import story_queue as sq

        wf_path = ROOT / ".github" / "workflows" / "12_cutout_longform_drama.yml"
        wf_text = wf_path.read_text(encoding="utf-8")
        data = yaml.safe_load(wf_text)

        # YAML 1.1 parses `on:` as boolean True
        on_block = data.get("on") or data.get(True)
        inputs = on_block["workflow_dispatch"]["inputs"]
        self.assertEqual(len(inputs), 12)
        self.assertEqual(
            list(inputs.keys()),
            [
                "mode",
                "series_slot",
                "ep_no",
                "custom_episode_id",
                "topic",
                "target_minutes",
                "watermark_handle",
                "drive_subfolder",
                "use_paid_image",
                "send_delivery",
                "only_shots",
                "batch_eps",
            ],
        )

        self.assertEqual(inputs["mode"]["type"], "choice")
        self.assertEqual(inputs["mode"]["default"], "auto_full")
        self.assertEqual(
            inputs["mode"]["options"],
            ["auto_full", "idea_intake", "custom_topic", "script_only", "render_from_script"],
        )

        self.assertEqual(inputs["series_slot"]["type"], "choice")
        self.assertEqual(inputs["series_slot"]["default"], "AUTO_NEXT")
        self.assertEqual(
            inputs["series_slot"]["options"],
            ["AUTO_NEXT", "S01", "S02", "S03", "S04", "S05", "ONESHOT"],
        )

        expected_ep_nos = ["AUTO_NEXT"] + [str(i) for i in range(1, 31)]
        self.assertEqual(inputs["ep_no"]["type"], "choice")
        self.assertEqual(inputs["ep_no"]["default"], "AUTO_NEXT")
        self.assertEqual(inputs["ep_no"]["options"], expected_ep_nos)

        self.assertEqual(inputs["custom_episode_id"]["type"], "string")
        self.assertEqual(inputs["custom_episode_id"]["default"], "")
        self.assertEqual(inputs["topic"]["type"], "string")
        self.assertEqual(inputs["topic"]["default"], "")

        self.assertEqual(inputs["target_minutes"]["type"], "choice")
        self.assertEqual(inputs["target_minutes"]["default"], "AUTO_FROM_SHEET")
        self.assertEqual(inputs["target_minutes"]["options"], ["AUTO_FROM_SHEET", "1", "8", "15", "25", "40"])

        self.assertEqual(inputs["watermark_handle"]["type"], "choice")
        self.assertEqual(inputs["watermark_handle"]["default"], "@mititamnan")
        self.assertEqual(
            inputs["watermark_handle"]["options"],
            ["@mititamnan", "@suttadailyth", "@khalaprawat", "@wureqphysics", "@lukthammaetob"],
        )

        self.assertEqual(inputs["drive_subfolder"]["type"], "choice")
        self.assertEqual(inputs["drive_subfolder"]["default"], "12_ละครยาว_25D")
        self.assertEqual(inputs["drive_subfolder"]["options"], ["12_ละครยาว_25D"])

        self.assertEqual(inputs["use_paid_image"]["type"], "boolean")
        self.assertIs(inputs["use_paid_image"]["default"], False)
        self.assertEqual(inputs["send_delivery"]["type"], "boolean")
        self.assertIs(inputs["send_delivery"]["default"], True)

        # Zero-Cost Locks & MODE12_GAS_URL wiring
        job_env = data["jobs"]["cutout_longform_drama"]["env"]
        self.assertEqual(job_env["USE_PAID_IMAGE"], "false")
        self.assertEqual(job_env["DHARMA_GAS_URL"], "${{ secrets.MODE12_GAS_URL || secrets.DHARMA_GAS_URL }}")
        self.assertNotIn("HF_TOKEN", wf_text)

        # Candidate ID resolution rules (S01+1 -> S01_DAY01, S02+1 -> S02_DAY01/S02_EP01, ONESHOT+1 -> OS01_EP01)
        self.assertEqual(sq.build_episode_id_candidates("S01", "1"), ["S01_DAY01", "S01_EP01"])
        self.assertEqual(sq.build_episode_id_candidates("S02", "1"), ["S02_DAY01", "S02_EP01"])
        self.assertEqual(
            sq.build_episode_id_candidates("ONESHOT", "1")[:2],
            ["OS01_EP01", "ONESHOT_01"],
        )
        self.assertEqual(sq.build_episode_id_candidates("AUTO_NEXT", "3"), ["S01_DAY03", "S01_EP03"])
        self.assertEqual(sq.build_episode_id_candidates("AUTO_NEXT", "AUTO_NEXT"), [])
        self.assertEqual(sq.build_episode_id_candidates("S02", "AUTO_NEXT"), [])

        # Effective episode selection rules (including .md/.json custom_episode_id -> script_path)
        sel_s01 = rm12.resolve_episode_selection(series_slot="S01", ep_no="1", env_episode_id="")
        self.assertEqual(sel_s01["episode_id"], "S01_DAY01")
        self.assertEqual(sel_s01["candidate_episode_ids"], ["S01_DAY01", "S01_EP01"])
        self.assertTrue(sel_s01["is_explicit"])

        sel_os = rm12.resolve_episode_selection(series_slot="ONESHOT", ep_no="1", env_episode_id="")
        self.assertEqual(sel_os["episode_id"], "OS01_EP01")
        self.assertEqual(sel_os["candidate_episode_ids"][:2], ["OS01_EP01", "ONESHOT_01"])

        sel_slot_auto = rm12.resolve_episode_selection(series_slot="S02", ep_no="AUTO_NEXT", env_episode_id="")
        self.assertEqual(sel_slot_auto["series_slot"], "S02")
        self.assertEqual(sel_slot_auto["candidate_episode_ids"], [])
        self.assertTrue(sel_slot_auto["is_explicit"])

        sel_path = rm12.resolve_episode_selection(
            series_slot="S01",
            ep_no="1",
            custom_episode_id="output/custom/ep_script.md",
            env_episode_id="",
        )
        self.assertEqual(sel_path["script_path"], "output/custom/ep_script.md")
        self.assertEqual(sel_path["episode_id"], "")

        self.assertEqual(rm12.resolve_effective_episode_id("AUTO_NEXT", "", env_episode_id=""), "")
        self.assertEqual(rm12.resolve_effective_episode_id("S01_DAY02", "", env_episode_id=""), "S01_DAY02")
        self.assertEqual(rm12.resolve_effective_episode_id("S01_DAY02", "S02_DAY01", env_episode_id=""), "S02_DAY01")
        self.assertEqual(rm12.resolve_effective_episode_id("AUTO_NEXT", "S02_DAY05", env_episode_id=""), "S02_DAY05")

        # Live queue candidate probing (S02 + 1 -> tries S02_DAY01, falls through to S02_EP01)
        probed_eps: list[str] = []
        sample_script_md = (
            "# S02 EP01\n## Chapter 1: เปิดเรื่อง [bgm=tense_clock]\n"
            "### SHOT [id=ch01_s01 | template=two_shot_dialogue | bg=classroom_day | speaker=pete | chars=pete:neutral@left]\n"
            "[pete|dialogue|neutral] ทดสอบตอนหนึ่ง\n"
        )

        def _fake_gas_pop(gas_url, sheet_id, tab, timeout=35, *, episode_id="", series_slot=""):
            probed_eps.append(episode_id)
            if episode_id == "S02_EP01":
                return sq._normalize_queue_entry(
                    {"EP_ID": "S02_EP01", "Status": "SCRIPT_READY", "Target_Minutes": 15, "Topic": "S02 Test"},
                    sample_script_md,
                    source="gas_native",
                    spreadsheet_id=sheet_id,
                    sheet_name=tab,
                )
            return None

        with (
            mock.patch.object(sq, "_try_fetch_via_gas_native", side_effect=_fake_gas_pop),
            mock.patch.object(sq, "_try_fetch_via_gas_visual_bank", return_value=None),
        ):
            hit = sq.fetch_next_ready_story(
                gas_url="https://gas.example/exec",
                allow_gdrive_cli=False,
                series_slot="S02",
                ep_no="1",
            )
        self.assertIsNotNone(hit)
        self.assertEqual(hit["ep_id"], "S02_EP01")
        self.assertEqual(hit["target_minutes"], 15)
        self.assertEqual(probed_eps, ["S02_DAY01", "S02_EP01"])

        # Series-slot filtering for `S02` + `AUTO_NEXT` picks first SCRIPT_READY row in S02
        mixed_rows = [
            {"EP_ID": "S01_DAY01", "Status": "SCRIPT_READY", "Series_Group": "S01"},
            {"EP_ID": "S02_EP01", "Status": "RENDERED", "Series_Group": "S02"},
            {"EP_ID": "S02_EP02", "Status": "SCRIPT_READY", "Series_Group": "S02"},
            {"EP_ID": "OS01_EP01", "Status": "SCRIPT_READY", "Story_Mode": "ONESHOT"},
        ]
        self.assertEqual(sq.find_story_row(mixed_rows, series_slot="S02")["EP_ID"], "S02_EP02")
        self.assertEqual(sq.find_story_row(mixed_rows, series_slot="ONESHOT")["EP_ID"], "OS01_EP01")
        self.assertEqual(sq.find_story_row(mixed_rows, series_slot="AUTO_NEXT")["EP_ID"], "S01_DAY01")

        self.assertEqual(rm12.resolve_target_minutes("AUTO_FROM_SHEET", mode="auto_full", queue_target_minutes=12), 12)
        self.assertEqual(rm12.resolve_target_minutes("AUTO_FROM_SHEET", mode="auto_full", queue_target_minutes=None), 8)
        self.assertEqual(rm12.resolve_target_minutes("AUTO_FROM_SHEET", mode="custom_topic"), 25)
        self.assertEqual(rm12.resolve_target_minutes("15", mode="auto_full", queue_target_minutes=8), 15)

        # CLI parser accepts all 5 modes + --series_slot + --ep_no + AUTO_FROM_SHEET + custom_episode_id
        args = rm12.build_arg_parser().parse_args(
            [
                "--mode", "idea_intake",
                "--series_slot", "S02",
                "--ep_no", "1",
                "--custom_episode_id", "",
                "--target_minutes", "AUTO_FROM_SHEET",
                "--topic", "",
            ]
        )
        self.assertEqual(args.mode, "idea_intake")
        self.assertEqual(args.series_slot, "S02")
        self.assertEqual(args.ep_no, "1")
        self.assertEqual(args.target_minutes, "AUTO_FROM_SHEET")

        # idea_intake mode stages story_bible + script.md cleanly without triggering full MP4 render
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(rm12, "render_all_chapters") as m_render:
                summary = rm12.run_pipeline(
                    mode="idea_intake",
                    topic="เรื่องใหม่ทดสอบไอเดีย",
                    target_minutes="1",
                    output_dir=td,
                    deliver=False,
                    use_queue=False,
                )
            self.assertEqual(summary["mode"], "idea_intake")
            self.assertEqual(summary["intake_source"], "custom_idea")
            self.assertTrue(Path(summary["script_md"]).is_file())
            m_render.assert_not_called()

    def test_mode12_sentence_boundary_grouping_max220_and_read_timeout_split_fallback(self) -> None:
        import base64
        import requests

        # 1) group_consecutive_shot_lines caps at max_chars=220 strictly at complete line boundaries
        l1 = "เสียงกริ่งโรงเรียนดังลั่นปลุกผมตื่นกลางห้องเรียนม.6 ทั้งที่เมื่อกี้ผมเพิ่งสอบตกทีแคสจนหมดอนาคต"
        l2 = "ผมรีบคว้ามือถือขึ้นมาเช็กปฏิทิน ตัวเลขสีแดงย้ำชัดว่าผมย้อนเวลากลับมาก่อนสอบจริงสามสิบวันเป๊ะ"
        l3 = "ชาติก่อนผมพังเพราะอ่านหนังสือแบบไร้ทิศทาง แต่รอบนี้ผมจำจุดออกข้อสอบโหดทุกชุดได้ขึ้นใจหมดแล้ว"
        l4 = "คืนนี้ผมจะเริ่มวางแผนติวเข้มใหม่ตั้งแต่บทแรกแบบไม่ยอมเสียเวลาแม้แต่นาทีเดียว"
        lines = [
            {"speaker": "narrator", "text": t, "emotion": "determined", "type": "narration", "voice_id": "Puck"}
            for t in (l1, l2, l3, l4)
        ]
        groups = am12.group_consecutive_shot_lines(lines, max_chars=220)
        self.assertGreaterEqual(len(groups), 2)
        for grp in groups:
            merged = " ".join(ln["text"] for _, ln in grp)
            if len(grp) > 1:
                self.assertLessEqual(len(merged), 220)
            # Every group preserves exact locked speaker & voice_id
            for _, ln in grp:
                self.assertEqual(ln["speaker"], "narrator")
                self.assertEqual(ln["voice_id"], "Puck")
        # Every original line is preserved 100% intact (never cut mid-sentence)
        flattened = [ln["text"] for grp in groups for _, ln in grp]
        self.assertEqual(flattened, [l1, l2, l3, l4])

        # Single line > 220 chars still stays intact in its own group (never sliced mid-sentence)
        long_single = l1 + " " + l2 + " " + l3
        self.assertGreater(len(long_single), 220)
        single_groups = am12.group_consecutive_shot_lines(
            [{"speaker": "narrator", "text": long_single, "emotion": "serious", "type": "narration", "voice_id": "Puck"}],
            max_chars=220,
        )
        self.assertEqual(len(single_groups), 1)
        self.assertEqual(single_groups[0][0][1]["text"], long_single)

        # 2) _synthesize_gemini_tts_shot uses (15, 120) timeout and splits strictly at sentence boundary after 2 consecutive ReadTimeouts
        multi_sentence = f"{l1}\n{l2}\n{l3}"
        self.assertGreater(len(multi_sentence), 160)

        t_arr = np.linspace(0.0, 1.0, 24000, endpoint=False, dtype=np.float32)
        pcm_1s = (np.sin(2.0 * np.pi * 150.0 * t_arr) * 10000.0).astype("<i2")
        b64_pcm = base64.b64encode(pcm_1s.tobytes()).decode("ascii")

        timeouts_seen: list = []
        voices_seen: list[str] = []
        prompts_seen: list[str] = []

        class _FakeOkResp:
            status_code = 200

            def json(self):
                return {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"inlineData": {"mimeType": "audio/L16;rate=24000", "data": b64_pcm}}
                                ]
                            }
                        }
                    ]
                }

        def _fake_post(url, json=None, timeout=None):
            timeouts_seen.append(timeout)
            voice_name = (
                ((json or {}).get("generationConfig") or {})
                .get("speechConfig", {})
                .get("voiceConfig", {})
                .get("prebuiltVoiceConfig", {})
                .get("voiceName", "")
            )
            prompt_txt = ((((json or {}).get("contents") or [{}])[0].get("parts") or [{}])[0]).get("text", "")
            voices_seen.append(voice_name)
            prompts_seen.append(prompt_txt)
            # First 2 calls on the full multi-sentence block hit ReadTimeout
            if len(timeouts_seen) <= 2:
                raise requests.ReadTimeout("HTTPSConnectionPool: Read timed out. (read timeout=120)")
            return _FakeOkResp()

        with (
            mock.patch.dict(am12._KEY_COOLDOWN_UNTIL, {}, clear=True),
            mock.patch.dict(am12._KEY_LAST_USED_AT, {}, clear=True),
            mock.patch.object(am12.requests, "post", side_effect=_fake_post),
            mock.patch.object(am12.time, "sleep"),
        ):
            res = am12._synthesize_gemini_tts_shot(
                multi_sentence,
                speaker="narrator",
                mood="tense_clock",
                emotion="determined",
                line_type="narration",
                keys=["KEY_1", "KEY_2", "KEY_3", "KEY_4"],
                max_rounds=2,
            )

        self.assertIsNotNone(res)
        joined_samples, engine = res
        self.assertEqual(engine, f"gemini_tts:{am12.GEMINI_TTS_MODEL}")
        # Every request used the upgraded (15, 120) timeout
        self.assertTrue(all(to == (15, 120) for to in timeouts_seen), f"Expected (15, 120), got {timeouts_seen}")
        # 2 timed-out full-block calls + 2 successful split-half calls (no burning all 4 keys x 2 rounds!)
        self.assertEqual(len(timeouts_seen), 4)
        # Voice stayed 100% locked and verbatim 3.8 TTS never leaked English "Say in " prefix
        self.assertEqual(set(voices_seen), {"Puck"})
        self.assertTrue(
            all("Say in " not in p for p in prompts_seen),
            f"English style prefix leaked into verbatim 3.8 TTS prompt: {prompts_seen}",
        )
        # Joined duration includes both ~1.0s halves + 0.22s natural sentence pause (~2.22s)
        joined_dur = len(joined_samples) / float(am12.SAMPLE_RATE)
        self.assertGreaterEqual(joined_dur, 2.15)
        self.assertLessEqual(joined_dur, 2.35)
        # Verify the 2 split halves broke cleanly at complete line/sentence boundaries (never mid-sentence)
        half1_body = prompts_seen[2].splitlines()[-1]
        half2_body = prompts_seen[3].splitlines()[-1]
        self.assertIn("ทีแคส", half1_body)
        self.assertIn("ข้อสอบโหดทุกชุด", half2_body)

        # 3) Unbreakable single-clause text with no sentence boundary returns None (never cuts mid-sentence)
        self.assertIsNone(am12.split_text_at_sentence_boundary("ก" * 200))



    def test_mode12_429_round_exhausted_backoff_is_65s(self):
        import engine.cutout_drama.audio_mixer as am12

        sleeps = []

        class _Resp429:
            status_code = 429
            text = "RESOURCE_EXHAUSTED"

        am12._KEY_COOLDOWN_UNTIL.clear()
        with mock.patch.object(am12.requests, "post", return_value=_Resp429()),              mock.patch.object(am12.time, "sleep", side_effect=lambda s: sleeps.append(float(s))),              mock.patch.object(am12, "_should_pace_gemini_calls", return_value=False):
            res = am12._synthesize_gemini_tts_shot(
                "ทดสอบระบบรอหกสิบห้าวินาที",
                speaker="narrator",
                mood="calm",
                emotion="neutral",
                line_type="narration",
                keys=["KEY_A", "KEY_B"],
                max_rounds=2,
                backoff_base_sec=8.0,
            )

        self.assertIsNone(res)
        self.assertTrue(
            any(s >= 65.0 for s in sleeps),
            f"Expected >=65s backoff on 429 round exhaustion, got sleeps={sleeps}",
        )

    def test_mode12_workflow_has_tts_cache_and_no_edge_dropdown(self):
        wf_text = (ROOT / ".github" / "workflows" / "12_cutout_longform_drama.yml").read_text(encoding="utf-8")
        self.assertIn("actions/cache/restore@v4", wf_text)
        self.assertIn("actions/cache/save@v4", wf_text)
        self.assertIn("output/mode12_run/_audio_work/_line_tts_cache", wf_text)
        self.assertIn("if: always()", wf_text)
        self.assertNotIn("EDGE_FULL_EPISODE", wf_text)

    def test_paid_image_multikey_resolution_and_rotation(self):
        import os
        import base64
        import io
        from PIL import Image
        import scripts.auto_thumbnail_engine as ate
        import scripts.production_delivery as pd
        import scripts.nano_banana_hybrid as nbh

        env_on = {
            "USE_PAID_IMAGE": "true",
            "GEMINI_IMAGE_PAID_KEY": "KEY_PAID_1, KEY_PAID_2 ; KEY_PAID_3\nKEY_PAID_1",
        }
        env_off = {
            "USE_PAID_IMAGE": "false",
            "GEMINI_IMAGE_PAID_KEY": "KEY_PAID_1,KEY_PAID_2",
        }

        self.assertEqual(ate.resolve_paid_image_api_keys(env=env_on), ["KEY_PAID_1", "KEY_PAID_2", "KEY_PAID_3"])
        self.assertEqual(ate.resolve_paid_image_api_key(env=env_on), "KEY_PAID_1")
        self.assertEqual(ate.resolve_paid_image_api_keys(env=env_off), [])

        self.assertEqual(pd.resolve_paid_image_api_keys(env=env_on), ["KEY_PAID_1", "KEY_PAID_2", "KEY_PAID_3"])
        self.assertEqual(pd.resolve_paid_image_api_key(env=env_on), "KEY_PAID_1")
        self.assertEqual(pd.resolve_paid_image_api_keys(env=env_off), [])

        self.assertEqual(nbh.get_paid_image_keys(env=env_on), ["KEY_PAID_1", "KEY_PAID_2", "KEY_PAID_3"])
        self.assertEqual(nbh.get_paid_image_keys(env=env_off), [])

        # Verify generate_paid_cover_image rotates from KEY_PAID_1 (429) -> KEY_PAID_2 (200)
        buf = io.BytesIO()
        Image.new("RGB", (64, 36), (20, 40, 80)).save(buf, format="PNG")
        b64_png = base64.b64encode(buf.getvalue()).decode("ascii")
        called_urls = []

        class _FakeResp:
            def __init__(self, code, payload=None):
                self.status_code = code
                self._payload = payload or {}
                self.text = "err" if code != 200 else "ok"

            def json(self):
                return self._payload

        def _fake_post(url, **kwargs):
            called_urls.append(url)
            if "key=KEY_PAID_1" in url:
                return _FakeResp(429)
            return _FakeResp(200, {
                "candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": b64_png}}]}}]
            })

        with tempfile.TemporaryDirectory() as td:
            out_img = Path(td) / "cover.jpg"
            with mock.patch.dict(os.environ, env_on, clear=False),                  mock.patch.object(ate.requests, "post", side_effect=_fake_post),                  mock.patch.object(ate.time, "sleep", return_value=None):
                ok = ate.generate_paid_cover_image("test cover", out_img)
            self.assertTrue(ok)
            self.assertTrue(out_img.is_file())
            self.assertTrue(any("key=KEY_PAID_1" in u for u in called_urls))
            self.assertTrue(any("key=KEY_PAID_2" in u for u in called_urls))



    def test_tts_migrated_off_deprecated_25_preview_and_free_first_paid_last_fallback(self):
        import os
        import base64
        import numpy as np
        import scripts.gemini_client as gc
        import scripts.shared_media_core as smc
        import scripts.auto_thumbnail_engine as ate
        import engine.cutout_drama.audio_mixer as am12

        # 1) Mode 12 + Core TTS use gemini-3.8-flash-lite-tts (off deprecated 2.5-flash-preview-tts)
        self.assertEqual(am12.GEMINI_TTS_MODEL, "gemini-3.8-flash-lite-tts")
        self.assertNotIn("gemini-2.5-flash-preview-tts", am12.GEMINI_TTS_FALLBACK_MODELS)

        # 2) Paid image stays strictly locked when USE_PAID_IMAGE='false' even with GEMINI_IMAGE_PAID_KEY set
        env_strict = {
            "GEMINI_API_KEYS": "FREE_KEY_1,FREE_KEY_2",
            "GEMINI_IMAGE_PAID_KEY": "PAID_KEY_NOXA",
            "USE_PAID_IMAGE": "false",
        }
        self.assertEqual(ate.resolve_paid_image_api_keys(env=env_strict), [])

        # 3) LLM Free-First -> Paid-Last: if Free keys all 429, Paid fallback runs ONLY after Free
        llm_calls = []

        class _Resp:
            def __init__(self, code, payload=None):
                self.status_code = code
                self._payload = payload or {}
                self.text = "err" if code != 200 else "ok"

            def json(self):
                return self._payload

        def _fake_llm_post(url, **kwargs):
            llm_calls.append(url)
            if "key=FREE_KEY_" in url:
                return _Resp(429)
            return _Resp(200, {"candidates": [{"content": {"parts": [{"text": "{\"ok\": true}"}]}}]})

        with mock.patch.dict(os.environ, env_strict, clear=False),              mock.patch.object(gc.requests, "post", side_effect=_fake_llm_post),              mock.patch.object(gc.time, "sleep", return_value=None):
            txt, meta = gc.generate_content_with_rotation("hello", models=("gemini-4-helium",))

        self.assertTrue(meta["ok"])
        self.assertEqual(meta["key"], "PAID_KEY_NOXA")
        # Both Free keys were attempted BEFORE Paid key
        self.assertTrue("FREE_KEY_" in llm_calls[0] and "FREE_KEY_" in llm_calls[1])
        self.assertIn("PAID_KEY_NOXA", llm_calls[-1])

        # 4) Mode 12 TTS Free-First -> Paid-Last
        pcm = (np.sin(np.linspace(0, 200, 24000)) * 12000).astype(np.int16).tobytes()
        b64_pcm = base64.b64encode(pcm).decode("ascii")
        tts_calls = []

        def _fake_tts_post(url, **kwargs):
            tts_calls.append(url)
            if "key=FREE_KEY_" in url:
                return _Resp(429)
            return _Resp(200, {
                "candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/L16;rate=24000", "data": b64_pcm}}]}}]
            })

        am12._KEY_COOLDOWN_UNTIL.clear()
        with mock.patch.dict(os.environ, env_strict, clear=False),              mock.patch.object(am12.requests, "post", side_effect=_fake_tts_post),              mock.patch.object(am12.time, "sleep", return_value=None),              mock.patch.object(am12, "_should_pace_gemini_calls", return_value=False):
            res = am12._synthesize_gemini_tts_shot(
                "ทดสอบระบบคีย์ฟรีนำแล้วค่อยสำรองคีย์จ่าย",
                speaker="narrator",
                max_rounds=1,
                backoff_base_sec=0.0,
            )

        self.assertIsNotNone(res)
        self.assertEqual(res[1], "gemini_tts:gemini-3.8-flash-lite-tts")
        self.assertTrue("FREE_KEY_" in tts_calls[0] and "FREE_KEY_" in tts_calls[1])
        self.assertIn("PAID_KEY_NOXA", tts_calls[-1])
        self.assertIn("gemini-3.8-flash-lite-tts", tts_calls[-1])


if __name__ == "__main__":
    unittest.main()
