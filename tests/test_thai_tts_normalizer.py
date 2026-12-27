# -*- coding: utf-8 -*-
"""Unit tests for config/thai_pronunciation.json and scripts/thai_tts_normalizer.py."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import thai_tts_normalizer as ttn  # noqa: E402


class TestThaiPronunciationDict(unittest.TestCase):
    def test_default_dict_exists_valid_and_has_required_terms(self) -> None:
        dict_path = ROOT / "config" / "thai_pronunciation.json"
        self.assertTrue(dict_path.is_file())
        data = json.loads(dict_path.read_text(encoding="utf-8"))
        self.assertIsInstance(data, dict)
        self.assertGreaterEqual(len(data), 30)
        for k, v in data.items():
            self.assertIsInstance(k, str)
            self.assertIsInstance(v, str)
            self.assertTrue(k.strip())
            self.assertTrue(v.strip())
        for term in ("ภิกษุ", "อริยสัจ", "สังสารวัฏ", "ปฏิจจสมุปบาท", "อยุธยา", "สุโขทัย"):
            self.assertIn(term, data)


class TestThaiTtsNormalizer(unittest.TestCase):
    def test_normalizes_default_terms_without_mutating_subtitle_text(self) -> None:
        subtitle = "ภิกษุแสดงอริยสัจและปฏิจจสมุปบาทเพื่อออกจากสังสารวัฏ สมัยอยุธยาและสุโขทัย"
        original_copy = str(subtitle)
        spoken = ttn.normalize_for_tts(subtitle)

        self.assertEqual(subtitle, original_copy)
        self.assertIn("ภิก-สุ", spoken)
        self.assertIn("อะ-ริ-ยะ-สัด", spoken)
        self.assertIn("ปะ-ติด-จะ-สะ-หมุบ-บาด", spoken)
        self.assertIn("สัง-สา-ระ-วัด", spoken)
        self.assertIn("อะ-ยุด-ทะ-ยา", spoken)
        self.assertIn("สุ-โข-ไท", spoken)
        # Original spelling preserved in subtitle string
        self.assertIn("ปฏิจจสมุปบาท", subtitle)
        self.assertIn("อยุธยา", subtitle)

    def test_custom_dict_path_str_and_path_and_comment_skip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            custom_path = Path(td) / "custom_dict.json"
            custom_path.write_text(
                json.dumps(
                    {
                        "_comment": "ignore me",
                        "ภิกษุ": "ภิก-สุ-พิเศษ",
                        "คำเฉพาะ": "คำ-ฉะ-เพาะ",
                        "bad_int": 123,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            out_path = ttn.normalize_for_tts("ภิกษุกล่าวคำเฉพาะ _comment", custom_path)
            out_str = ttn.normalize_for_tts("ภิกษุกล่าวคำเฉพาะ", str(custom_path))
            self.assertEqual(out_path, "ภิก-สุ-พิเศษกล่าวคำ-ฉะ-เพาะ _comment")
            self.assertEqual(out_str, "ภิก-สุ-พิเศษกล่าวคำ-ฉะ-เพาะ")

            loaded = ttn.load_pronunciation_dict(custom_path)
            self.assertEqual(loaded, {"ภิกษุ": "ภิก-สุ-พิเศษ", "คำเฉพาะ": "คำ-ฉะ-เพาะ"})

    def test_missing_or_corrupt_dict_fails_open(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "does_not_exist.json"
            self.assertEqual(ttn.load_pronunciation_dict(missing), {})
            self.assertEqual(ttn.normalize_for_tts("ทดสอบ", missing), "ทดสอบ")

            corrupt = Path(td) / "corrupt.json"
            corrupt.write_text("{not-json", encoding="utf-8")
            self.assertEqual(ttn.load_pronunciation_dict(corrupt), {})
            self.assertEqual(ttn.normalize_for_tts("ทดสอบ", corrupt), "ทดสอบ")

    def test_longest_match_and_no_cascading_replace(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            custom_path = Path(td) / "cascade.json"
            custom_path.write_text(
                json.dumps(
                    {
                        "อยุธยา": "อะ-ยุด-ทะ-ยา",
                        "กรุงศรีอยุธยา": "กรุง-สี-อะ-ยุด-ทะ-ยา",
                        "กข": "คง",
                        "คง": "ผิดพลาด",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            out = ttn.normalize_for_tts("กรุงศรีอยุธยา กข", custom_path)
            self.assertEqual(out, "กรุง-สี-อะ-ยุด-ทะ-ยา คง")
            self.assertNotIn("ผิดพลาด", out)

    def test_mode_backwards_compatibility_and_punctuation(self) -> None:
        anime_out = ttn.normalize_for_tts("EP.1 ได้รับ skill ใหม่?? สุดยอด!!", mode="ANIME")
        self.assertIn("ตอนที่ 1", anime_out)
        self.assertIn("สกิล", anime_out)
        self.assertNotIn("?", anime_out)
        self.assertNotIn("!!", anime_out)

        dharma_out = ttn.normalize_for_tts("เดินเบาๆ ตามมรรคกับ skill ใจ", mode="DHARMA")
        self.assertIn("เบา เบา", dharma_out)
        # DHARMA mode must not rewrite English loanwords like ANIME mode does
        self.assertIn("skill", dharma_out)
        self.assertNotIn("สกิล", dharma_out)

    def test_empty_and_whitespace(self) -> None:
        self.assertEqual(ttn.normalize_for_tts(""), "")
        self.assertEqual(ttn.normalize_for_tts("   "), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
