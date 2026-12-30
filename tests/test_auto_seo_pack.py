# -*- coding: utf-8 -*-
"""Unit tests for scripts/auto_seo_pack.py (100% mocked HTTP, zero live calls)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import auto_seo_pack as seo  # noqa: E402


def _mock_resp(status_code: int = 200, payload: dict | None = None, text: str = ""):
    resp = mock.MagicMock()
    resp.status_code = status_code
    resp.text = text or (json.dumps(payload, ensure_ascii=False) if payload is not None else "")
    resp.json.return_value = payload if payload is not None else {}
    return resp


SAMPLE_SRT = """1
00:00:00,000 --> 00:00:04,500
สวัสดีครับ วันนี้เราจะมาเล่าเรื่องอริยสัจสี่

2
00:00:25,000 --> 00:00:31,000
จุดเริ่มต้นของความทุกข์อยู่ที่ความยึดมั่นถือมั่น

3
00:01:10,200 --> 00:01:18,000
ทางดับทุกข์ที่ทำได้จริงในชีวิตประจำวัน

4
00:02:05,000 --> 00:02:12,000
บทสรุปและข้อคิดก่อนนอนสำหรับทุกคน
"""


class TestAutoSeoPack(unittest.TestCase):
    def test_parse_srt_and_build_timestamps(self) -> None:
        entries = seo.parse_srt(SAMPLE_SRT)
        self.assertEqual(len(entries), 4)
        self.assertEqual(entries[0]["start_ts"], "00:00")
        self.assertEqual(entries[2]["start_ts"], "01:10")
        ts_lines = seo.build_timestamps_from_srt(entries, max_points=4)
        self.assertTrue(ts_lines[0].startswith("00:00 "))
        self.assertTrue(any(ln.startswith("01:10 ") for ln in ts_lines))
        self.assertEqual(len(ts_lines), 4)

    def test_gemini_success_writes_meta_json_and_caption_txt(self) -> None:
        gemini_json = {
            "youtube": {
                "titles": [
                    "อริยสัจสี่เข้าใจง่ายใน 3 นาที",
                    "ทำไมใจเรายังทุกข์? คำตอบจากพุทธพจน์",
                    "ปลดล็อกความทุกข์ด้วยหลักธรรมที่ทำได้จริง",
                ],
                "description_intro": "สรุปอริยสัจสี่แบบภาษาคนจริง\nฟังจบแล้ววางความทุกข์ลงได้เบาขึ้นทันที",
                "timestamps": [
                    "00:00 เปิดเรื่องอริยสัจสี่",
                    "00:25 ต้นเหตุของความทุกข์",
                    "01:10 ทางดับทุกข์ในชีวิตจริง",
                    "02:05 บทสรุป",
                ],
                "reference": "ธัมมจักกัปปวัตตนสูตร (SN 56.11)",
                "hashtags": ["#อริยสัจสี่", "#พระไตรปิฎก", "#ธรรมะ", "#ข้อคิดชีวิต", "#SuttaCentral"],
                "pinned_comment": "ฟังจบแล้วอยากเริ่มฝึกข้อไหนก่อน คอมเมนต์มาแลกเปลี่ยนกันครับ",
            },
            "tiktok": {
                "caption": "เคยสงสัยไหมว่าทำไมเราถึงทุกข์ซ้ำๆ\nฟังจบแล้วลองตอบตัวเองในคอมเมนต์",
                "hashtags": ["#ธรรมะ", "#อริยสัจสี่", "#ข้อคิด", "#คลิปสั้น", "#พุทธศาสนา"],
            },
            "facebook": {
                "caption": "บทเรียนสั้นๆ เรื่องอริยสัจสี่ที่เอาไปใช้ลดความเครียดได้จริง ส่งต่อให้คนที่กำลังเหนื่อยใจครับ",
                "hashtags": ["#ธรรมะ", "#กำลังใจ", "#ข้อคิดชีวิต", "#พระไตรปิฎก", "#แชร์ต่อได้บุญ"],
            },
        }
        payload = {
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {"text": "internal thought should be skipped", "thought": True},
                            {"text": json.dumps(gemini_json, ensure_ascii=False)},
                        ]
                    },
                }
            ]
        }

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            script_p = td_p / "EP01_script.txt"
            srt_p = td_p / "EP01.srt"
            out_dir = td_p / "out"
            script_p.write_text("เนื้อหาบทพากย์อริยสัจสี่สำหรับทดสอบ", encoding="utf-8")
            srt_p.write_text(SAMPLE_SRT, encoding="utf-8")

            env = {
                "GEMINI_API_KEYS": "AIzaFreeTestKey111111, AIzaBlockedNOXA",
                "GEMINI_IMAGE_PAID_KEY": "AIzaPaidImgKey999999",
            }
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                seo, "generate_content_with_rotation", wraps=seo.generate_content_with_rotation
            ), mock.patch("gemini_client.requests.post", return_value=_mock_resp(200, payload)) as mock_post:
                res = seo.generate_seo_pack(
                    "EP01",
                    "อริยสัจสี่",
                    out_dir,
                    script_path=script_p,
                    srt_path=srt_p,
                    mode="01",
                )

            self.assertFalse(res["used_fallback"])
            mock_post.assert_called_once()
            called_url = mock_post.call_args.args[0]
            self.assertIn(seo.SEO_GEMINI_MODEL, called_url)
            self.assertIn("AIzaFreeTestKey111111", called_url)
            self.assertNotIn("NOXA", called_url)
            self.assertNotIn("AIzaPaidImgKey999999", called_url)

            meta_path = out_dir / "EP01_meta.json"
            cap_path = out_dir / "EP01_caption.txt"
            self.assertTrue(meta_path.is_file())
            self.assertTrue(cap_path.is_file())

            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertEqual(meta["source"], f"gemini:{seo.SEO_GEMINI_MODEL}")
            self.assertEqual(meta["delivery_group"], "longform")
            self.assertEqual(len(meta["youtube"]["titles"]), 3)
            for t in meta["youtube"]["titles"]:
                self.assertLessEqual(len(t), 65)
            self.assertEqual(len(meta["youtube"]["description_intro"].splitlines()), 2)
            self.assertEqual(len(meta["youtube"]["hashtags"]), 5)
            self.assertIn("Timestamps:", meta["youtube"]["description"])
            self.assertIn("SN 56.11", meta["youtube"]["description"])
            self.assertIn("คอมเมนต์", meta["youtube"]["pinned_comment"])
            self.assertNotIn("tiktok", meta)
            self.assertEqual(len(meta["facebook"]["hashtags"]), 5)

            cap_txt = cap_path.read_text(encoding="utf-8")
            self.assertIn("=== YOUTUBE ===", cap_txt)
            self.assertNotIn("=== TIKTOK ===", cap_txt)
            self.assertIn("=== FACEBOOK ===", cap_txt)
            self.assertIn("Pinned Comment:", cap_txt)
            self.assertIn("#อริยสัจสี่", cap_txt)

    def test_normalization_clamps_titles_hashtags_lines_and_punctuation(self) -> None:
        raw = {
            "youtube": {
                "titles": [
                    "หัวข้อยาวมากกกก " * 8 + "??",
                ],
                "description_intro": "บรรทัดเดียวเท่านั้น!!",
                "timestamps": ["01:20 ช่วงกลาง"],
                "hashtags": ["แท็ก1", "#แท็ก2", "#แท็ก1", "#แท็ก3", "#แท็ก4", "#แท็ก5", "#แท็ก6"],
                "pinned_comment": "ชอบไหม?? ตอบเลย!!",
            },
            "facebook": {
                "caption": "แชร์เลย!!",
                "hashtags": ["one"],
            },
        }
        pack = seo.normalize_seo_pack(
            raw,
            episode="EP02",
            title="ทดสอบระบบ",
            mode="03",
            reference="บันทึกประวัติศาสตร์",
        )
        self.assertEqual(pack["delivery_group"], "longform")
        yt = pack["youtube"]
        self.assertEqual(len(yt["titles"]), 3)
        for t in yt["titles"]:
            self.assertLessEqual(len(t), 65)
            self.assertNotIn("??", t)
            self.assertNotIn("!!", t)
        self.assertEqual(len(yt["description_intro"].splitlines()), 2)
        self.assertTrue(yt["timestamps"][0].startswith("00:00"))
        self.assertEqual(len(yt["hashtags"]), 5)
        self.assertTrue(all(h.startswith("#") and " " not in h for h in yt["hashtags"]))
        self.assertNotIn("#shorts", [h.lower() for h in yt["hashtags"]])
        self.assertNotIn("??", yt["pinned_comment"])
        self.assertNotIn("!!", yt["pinned_comment"])
        self.assertNotIn("tiktok", pack)

        fb = pack["facebook"]
        self.assertNotIn("!!", fb["caption"])
        self.assertEqual(len(fb["hashtags"]), 5)

        short_raw = {
            "youtube_shorts": {
                "title": "คลิปสั้น?? 00:00 เปิดเรื่อง",
                "caption": "บรรทัด 1??\n00:10 ช่วงกลาง\nบรรทัด 2!!\nบรรทัด 3 เกิน",
                "hashtags": ["#a", "#b"],
            },
            "tiktok": {
                "caption": "บรรทัด 1??\nบรรทัด 2!!\nบรรทัด 3 เกิน",
                "hashtags": "#a #b",
            },
            "facebook_reels": {
                "caption": "รีลส์สนุกๆ!!",
                "hashtags": ["#reels"],
            },
        }
        spack = seo.normalize_seo_pack(short_raw, episode="EP09", title="อนิเมะตอนใหม่", mode="09")
        self.assertEqual(spack["delivery_group"], "shortform")
        self.assertIn("#Shorts", spack["youtube_shorts"]["hashtags"])
        self.assertNotIn("??", spack["youtube_shorts"]["title"])
        self.assertNotIn("00:10", spack["youtube_shorts"]["caption"])
        self.assertLessEqual(len(spack["tiktok"]["caption"].splitlines()), 2)
        self.assertNotIn("บรรทัด 3", spack["tiktok"]["caption"])
        self.assertEqual(len(spack["tiktok"]["hashtags"]), 5)
        self.assertEqual(len(spack["facebook_reels"]["hashtags"]), 5)
        scap = seo.format_caption_txt(spack)
        self.assertIn("=== YOUTUBE SHORTS ===", scap)
        self.assertIn("=== TIKTOK ===", scap)
        self.assertIn("=== FACEBOOK REELS ===", scap)
        self.assertNotIn("Timestamps:", scap)

    def test_fallback_when_no_free_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            srt_p = td_p / "EP03.srt"
            out_dir = td_p / "out"
            srt_p.write_text(SAMPLE_SRT, encoding="utf-8")

            with mock.patch.dict(os.environ, {}, clear=True), mock.patch(
                "gemini_client.requests.post"
            ) as mock_post:
                res = seo.generate_seo_pack(
                    "EP03",
                    "ความลับอยุธยา",
                    out_dir,
                    srt_path=srt_p,
                    mode="03",
                    reference="พงศาวดารกรุงศรีอยุธยา",
                )

            mock_post.assert_not_called()
            self.assertTrue(res["used_fallback"])
            meta = json.loads((out_dir / "EP03_meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["source"], "fallback")
            self.assertEqual(meta["fallback_reason"], "no_keys")
            self.assertEqual(meta["delivery_group"], "longform")
            self.assertEqual(len(meta["youtube"]["titles"]), 3)
            self.assertTrue(all(len(t) <= 65 for t in meta["youtube"]["titles"]))
            self.assertIn("พงศาวดารกรุงศรีอยุธยา", meta["youtube"]["description"])
            self.assertTrue(any(ln.startswith("01:10 ") for ln in meta["youtube"]["timestamps"]))
            self.assertEqual(len(meta["youtube"]["hashtags"]), 5)
            self.assertNotIn("tiktok", meta)
            self.assertEqual(len(meta["facebook"]["hashtags"]), 5)

    def test_fallback_on_api_errors_and_bad_json(self) -> None:
        scenarios = [
            ("http_429", _mock_resp(429, text="quota exceeded")),
            ("http_500", _mock_resp(500, text="server error")),
            ("bad_json", _mock_resp(200, {"candidates": [{"content": {"parts": [{"text": "not json {{{"}]}}]})),
            ("network_exc", requests.exceptions.ConnectionError("boom")),
        ]
        for label, side_effect in scenarios:
            with self.subTest(scenario=label), tempfile.TemporaryDirectory() as td:
                out_dir = Path(td)
                patch_kw = (
                    {"side_effect": side_effect}
                    if isinstance(side_effect, Exception)
                    else {"return_value": side_effect}
                )
                with mock.patch("gemini_client.requests.post", **patch_kw):
                    res = seo.generate_seo_pack(
                        "EP04",
                        "ทดสอบสำรอง",
                        out_dir,
                        keys=["AIzaFreeTestKey222222"],
                        mode="09",
                    )
                self.assertTrue(res["used_fallback"])
                self.assertTrue((out_dir / "EP04_meta.json").is_file())
                self.assertTrue((out_dir / "EP04_caption.txt").is_file())
                self.assertEqual(res["meta"]["source"], "fallback")

    def test_load_storyboard_json_and_cli_main(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            sb_p = td_p / "storyboard.json"
            sb_p.write_text(
                json.dumps(
                    {
                        "title": "ตำนานเงาลึกลับ",
                        "sutta_ref": "บันทึกตำนานโบราณ",
                        "scenes": [
                            {"narration": "คืนนั้นหมอกลงหนาจัดทั่วหุบเขา"},
                            {"narration": "เงาปริศนาเคลื่อนผ่านประตูหิน"},
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            loaded = seo.load_episode_content(script_path=sb_p)
            self.assertEqual(loaded["title_hint"], "ตำนานเงาลึกลับ")
            self.assertEqual(loaded["reference_hint"], "บันทึกตำนานโบราณ")
            self.assertIn("คืนนั้นหมอกลงหนาจัด", loaded["text"])

            out_dir = td_p / "cli_out"
            with mock.patch.dict(os.environ, {}, clear=True):
                rc = seo.main(
                    [
                        "--episode",
                        "EP09",
                        "--script",
                        str(sb_p),
                        "--mode",
                        "09",
                        "--output-dir",
                        str(out_dir),
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertTrue((out_dir / "EP09_meta.json").is_file())
            self.assertTrue((out_dir / "EP09_caption.txt").is_file())
            meta = json.loads((out_dir / "EP09_meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["title"], "ตำนานเงาลึกลับ")

    def test_strip_inline_hashtags_prevents_duplicates(self) -> None:
        raw = {
            "youtube": {
                "titles": ["ทำไมเราถึงทุกข์"],
                "description_intro": "บทสรุปสั้น\nเข้าใจง่าย",
                "timestamps": ["00:00 เปิดเรื่อง"],
                "reference": "UD1.1",
                "hashtags": ["#ธรรมะ", "#พระไตรปิฎก", "#มีสติ", "#ดับทุกข์", "#พุทธศาสนา"],
                "pinned_comment": "คุณคิดอย่างไรครับ",
            },
            "facebook": {
                "caption": "ความทุกข์มีเหตุปัจจัยเสมอ #ธรรมะ #เข้าใจชีวิต\nแชร์ให้คนที่คุณรักนะครับ #พัฒนาตนเอง",
                "hashtags": ["#ธรรมะ", "#เข้าใจชีวิต", "#พัฒนาตนเอง", "#พระไตรปิฎก", "#ความสุข"],
            },
        }
        pack = seo.normalize_seo_pack(
            raw,
            episode="TIPITAKA-UD1.1",
            title="ปฐมโพธิสูตร",
            mode="02",
            source="gemini:test",
            model="test-model",
        )
        self.assertNotIn("#", pack["facebook"]["caption"])
        self.assertEqual(pack["facebook"]["full_text"].count("#ธรรมะ"), 1)
        self.assertEqual(pack["facebook"]["full_text"].count("#เข้าใจชีวิต"), 1)

        sraw = {
            "youtube_shorts": {
                "title": "สรุปสั้น #ธรรมะ",
                "caption": "ฟังจบได้คิด #Shorts #ธรรมะ",
                "hashtags": ["#Shorts", "#ธรรมะ", "#คลิปสั้น", "#ข้อคิด", "#เตือนใจ"],
            },
            "tiktok": {
                "caption": "ลองสังเกตใจตัวเองดู #ธรรมะ #พระพุทธเจ้า #ดับทุกข์ #มีสติ #เตือนใจ\n#คลิปสั้น",
                "hashtags": ["#ธรรมะ", "#พระพุทธเจ้า", "#ดับทุกข์", "#มีสติ", "#เตือนใจ"],
            },
            "facebook_reels": {
                "caption": "สั้นๆ เข้าใจง่าย #ธรรมะ",
                "hashtags": ["#ธรรมะ", "#Reels", "#ข้อคิด", "#มีสติ", "#สั้นๆ"],
            },
        }
        spack = seo.normalize_seo_pack(sraw, episode="EP05", title="สติ", mode="05")
        self.assertNotIn("#", spack["tiktok"]["caption"])
        self.assertEqual(spack["tiktok"]["full_text"].count("#ธรรมะ"), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
