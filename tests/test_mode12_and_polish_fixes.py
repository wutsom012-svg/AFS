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
        from scipy.ndimage import distance_transform_edt, label as cc_label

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
            dist = distance_transform_edt(fg)
            rim = fg & (dist <= 2.0)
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
            lbl, n_c = cc_label(flat_pure)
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
        cmd = sr12.build_chapter_ffmpeg_cmd(Path("audio.wav"), Path("out.mp4"), fps=24)
        joined = " ".join(cmd)
        self.assertIn("-c:v libx264", joined)
        self.assertIn("-crf 24", joined)
        self.assertIn("-preset medium", joined)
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
    def test_watermark_opacity_075_and_dark_pill_for_modes_05_06_07_12(self) -> None:
        cfg = json.loads((ROOT / "assets" / "watermarks" / "config.json").read_text(encoding="utf-8"))
        for mode_code in ("05", "06", "07", "09", "10"):
            self.assertAlmostEqual(cfg[mode_code]["opacity"], 0.75, places=2)
            self.assertEqual(cfg[mode_code]["pill_bg"], "rgba(0,0,0,0.38)")
        # Zero-cost / untouched locks on Modes 01 & 04
        self.assertAlmostEqual(cfg["01"]["opacity"], 0.20, places=2)
        self.assertAlmostEqual(cfg["04"]["opacity"], 0.22, places=2)

        tpl = (ROOT / "engine" / "cutout_drama" / "template.html").read_text(encoding="utf-8")
        self.assertIn("rgba(255, 252, 245, 0.75)", tpl)
        self.assertIn("rgba(0, 0, 0, 0.38)", tpl)

        with tempfile.TemporaryDirectory() as td:
            logo = Path(td) / "logo.png"
            im = Image.new("RGBA", (180, 60), (0, 0, 0, 0))
            ImageDraw.Draw(im).rectangle((20, 15, 160, 45), fill=(255, 255, 255, 255))
            im.save(logo, format="PNG")
            out_png = smc.prepare_trimmed_watermark_png(
                logo, target_width=120, opacity=0.75, shadow=True, pill_bg="rgba(0,0,0,0.38)", out_path=Path(td) / "out.png"
            )
            with Image.open(out_png) as res_im:
                arr = np.asarray(res_im.convert("RGBA"))
            # Pill backdrop pixels have dark RGB (0,0,0) with alpha ~ 97 (0.38 * 255)
            pill_px = (arr[:, :, 0] == 0) & (arr[:, :, 1] == 0) & (arr[:, :, 2] == 0) & (arr[:, :, 3] >= 85) & (arr[:, :, 3] <= 115)
            self.assertGreater(int(pill_px.sum()), 200)


if __name__ == "__main__":
    unittest.main()
