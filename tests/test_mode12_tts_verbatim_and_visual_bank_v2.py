# -*- coding: utf-8 -*-
"""Unit tests for Mode 12 verbatim 3.8 TTS fix, Drive 16:9 BG priority, 04_props hydration, and Thai subline polish."""
from __future__ import annotations

import base64
import hashlib
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from engine.cutout_drama import audio_mixer as am12  # noqa: E402
from engine.cutout_drama import run_mode12 as rm12  # noqa: E402
from engine.cutout_drama import scene_renderer as sr12  # noqa: E402
from engine.cutout_drama import story_writer as sw12  # noqa: E402


class TestMode12TtsVerbatimAndVisualBankV2(unittest.TestCase):
    def test_gemini_38_verbatim_tts_sends_pure_thai_and_bumps_cache_salt(self) -> None:
        t = np.linspace(0.0, 1.2, int(24000 * 1.2), endpoint=False, dtype=np.float32)
        pcm = (np.sin(2.0 * np.pi * 145.0 * t) * 11000.0).astype("<i2")
        b64_pcm = base64.b64encode(pcm.tobytes()).decode("ascii")

        prompts_sent: list[str] = []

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
            txt = ((((json or {}).get("contents") or [{}])[0].get("parts") or [{}])[0]).get("text", "")
            prompts_sent.append(txt)
            return _FakeOkResp()

        for model_name in ("gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts"):
            prompts_sent.clear()
            with (
                mock.patch.dict(am12._KEY_COOLDOWN_UNTIL, {}, clear=True),
                mock.patch.dict(am12._KEY_LAST_USED_AT, {}, clear=True),
                mock.patch.object(am12.requests, "post", side_effect=_fake_post),
                mock.patch.object(am12.time, "sleep"),
                mock.patch.object(am12, "_should_pace_gemini_calls", return_value=False),
            ):
                res = am12._synthesize_gemini_tts_shot(
                    "สอบ TGAT รอบนี้ต้องผ่านให้ได้",
                    speaker="narrator",
                    mood="tense_clock",
                    emotion="shock",
                    line_type="narration",
                    keys=["KEY_VERBATIM_1"],
                    max_rounds=1,
                    backoff_base_sec=0.0,
                    model_name=model_name,
                )
            self.assertIsNotNone(res)
            self.assertEqual(len(prompts_sent), 1)
            sent = prompts_sent[0]
            self.assertIn("ทีแกต", sent)
            for forbidden in ("Say in", "storyteller", "dialogue"):
                self.assertNotIn(forbidden, sent, f"{model_name} leaked English token '{forbidden}' in {sent!r}")

        # Legacy helper remains intact
        legacy_styled = am12.build_gemini_tts_prompt("ทดสอบ", speaker="narrator", emotion="shock")
        self.assertIn("Say in ", legacy_styled)

        # Cache key salt bumped to verbatim_v2 so stale WAVs are invalidated automatically
        stem, digest = am12.compute_line_tts_cache_key("ch01_s01", 0, "Puck", "ทดสอบ")
        old_digest = hashlib.sha256("Puck|ทดสอบ".encode("utf-8")).hexdigest()
        expected_digest = hashlib.sha256("verbatim_v2|Puck|ทดสอบ".encode("utf-8")).hexdigest()
        self.assertEqual(digest, expected_digest)
        self.assertNotEqual(digest, old_digest)
        self.assertEqual(stem, f"ch01_s01_l00_Puck_{expected_digest[:16]}")

    def test_drive_bg_lookup_priority_and_16x9_upgrade(self) -> None:
        items_16x9 = [
            {"id": "f_p1_cls", "name": "classroom_day.png"},
            {"id": "f_p1_cafe", "name": "bg_cafe_day_16x9.jpg"},
        ]
        items_legacy = [
            {"id": "f_p4_cls", "name": "bg_classroom_day.jpg"},
            {"id": "f_p2_cls", "name": "bg_classroom_day_16x9.jpg"},
            {"id": "f_p2_lib", "name": "library_warm-16x9.png"},
            {"id": "f_p4_lib", "name": "bg_library_warm.jpg"},
            {"id": "f_p4_off_bare", "name": "office_day.jpg"},
            {"id": "f_p4_off_bg", "name": "bg_office_day.jpg"},
        ]
        lookup = rm12._build_drive_bg_lookup(items_16x9, items_legacy)

        # Priority 1: 02_backgrounds_16x9/ beats 02_backgrounds/*_16x9.* and legacy 02_backgrounds/
        self.assertEqual(lookup["classroom_day"]["id"], "f_p1_cls")
        self.assertEqual(lookup["classroom_day"]["priority"], 1)
        self.assertTrue(lookup["classroom_day"]["is_16x9"])

        self.assertEqual(lookup["cafe_day"]["id"], "f_p1_cafe")
        self.assertEqual(lookup["cafe_day"]["priority"], 1)
        self.assertTrue(lookup["cafe_day"]["is_16x9"])

        # Priority 2: 02_backgrounds/*_16x9.* / *-16x9.* beats legacy 02_backgrounds/
        self.assertEqual(lookup["library_warm"]["id"], "f_p2_lib")
        self.assertEqual(lookup["library_warm"]["priority"], 2)
        self.assertTrue(lookup["library_warm"]["is_16x9"])

        # Priority 4: Legacy 02_backgrounds/ prefers bg_<id>.* over <id>.*
        self.assertEqual(lookup["office_day"]["id"], "f_p4_off_bg")
        self.assertEqual(lookup["office_day"]["priority"], 4)
        self.assertFalse(lookup["office_day"]["is_16x9"])

        # End-to-end _ensure_missing_backgrounds upgrades existing local manifest BG to {bg_id}_16x9{ext}
        # and saves newly hydrated Drive BGs to {bg_id}{ext} while returning clean bg_id in resolved.
        with tempfile.TemporaryDirectory() as td:
            td_root = Path(td)
            (td_root / "backgrounds").mkdir(parents=True, exist_ok=True)
            local_cls = td_root / "backgrounds" / "classroom_day.png"
            Image.new("RGB", (64, 36), (100, 120, 140)).save(local_cls)
            local_cls.write_bytes(local_cls.read_bytes() + b"\x00" * 1200)

            manifest = {
                "backgrounds": [{"id": "classroom_day", "path": "backgrounds/classroom_day.png"}],
                "characters": [],
                "props": [],
            }
            bible = {
                "chapters": [
                    {
                        "chapter_id": 1,
                        "shots": [
                            {"shot_id": "s1", "bg": "classroom_day"},
                            {"shot_id": "s2", "bg": "library_warm"},
                            {"shot_id": "s3", "bg": "office_day"},
                        ],
                    }
                ]
            }

            downloaded: list[tuple[str, str]] = []

            def _fake_list(mode: str, **kwargs):
                if mode == "02_backgrounds_16x9":
                    return [{"id": "f_p1_cls", "name": "classroom_day.png"}]
                if mode == "02_backgrounds":
                    return [
                        {"id": "f_p2_lib", "name": "bg_library_warm_16x9.png"},
                        {"id": "f_p4_off", "name": "bg_office_day.jpg"},
                    ]
                return []

            def _fake_dl(fid: str, dest: Path) -> bool:
                downloaded.append((fid, dest.name))
                im = Image.new("RGB", (64, 36), (180, 160, 120))
                im.save(dest, format="PNG" if dest.suffix.lower() == ".png" else "JPEG")
                dest.write_bytes(dest.read_bytes() + b"\x00" * 1200)
                return True

            import dharma_drive_sync as dds

            with (
                mock.patch.dict("os.environ", {"MODE12_GAS_URL": "https://gas.example/exec"}, clear=False),
                mock.patch.object(dds, "list_visual_bank_images", side_effect=_fake_list),
                mock.patch.object(dds, "download_visual_bank_image", side_effect=_fake_dl),
            ):
                resolved = rm12._ensure_missing_backgrounds(bible, manifest, td_root)

            self.assertEqual(resolved, ["classroom_day", "library_warm", "office_day"])
            self.assertIn(("f_p1_cls", "classroom_day_16x9.png"), downloaded)
            self.assertIn(("f_p2_lib", "library_warm.png"), downloaded)
            self.assertIn(("f_p4_off", "office_day.jpg"), downloaded)

            by_id = {b["id"]: b["path"] for b in manifest["backgrounds"]}
            self.assertEqual(by_id["classroom_day"], "backgrounds/classroom_day_16x9.png")
            self.assertEqual(by_id["library_warm"], "backgrounds/library_warm.png")
            self.assertEqual(by_id["office_day"], "backgrounds/office_day.jpg")

    def test_preregister_drive_props_and_selective_hydration(self) -> None:
        self.assertEqual(rm12.normalize_prop_id("prop_gold_trophy.png"), "gold_trophy")
        self.assertEqual(rm12.normalize_prop_id("Exam-Ticket.PNG"), "exam_ticket")
        self.assertEqual(rm12.normalize_prop_id("prop_stopwatch"), "stopwatch")

        with tempfile.TemporaryDirectory() as td:
            td_root = Path(td)
            (td_root / "props").mkdir(parents=True, exist_ok=True)
            manifest = {
                "backgrounds": [{"id": "classroom_day", "path": "backgrounds/classroom_day.png"}],
                "characters": [
                    {
                        "id": "pete",
                        "name_th": "พีท",
                        "gender": "male",
                        "emotions": {"neutral": {"path": "../sprites/m12/pete/neutral.png"}},
                    }
                ],
                "props": [
                    {"id": "countdown_calendar", "path": "props/countdown_calendar.png"},
                ],
            }
            # Put existing local prop on disk so it is not re-downloaded
            cal_path = td_root / "props" / "countdown_calendar.png"
            Image.new("RGBA", (32, 32), (255, 0, 0, 255)).save(cal_path)

            drive_props = [
                {"id": "fid_trophy", "name": "prop_gold_trophy.png"},
                {"id": "fid_unused", "name": "unused_umbrella.png"},
                {"id": "fid_ticket", "name": "exam_ticket.png"},
            ]
            dl_calls: list[tuple[str, str]] = []

            def _fake_list(mode: str, **kwargs):
                return list(drive_props) if mode == "04_props" else []

            def _fake_dl(fid: str, dest: Path) -> bool:
                dl_calls.append((fid, dest.name))
                Image.new("RGBA", (48, 48), (240, 200, 40, 255)).save(dest, format="PNG")
                return True

            import dharma_drive_sync as dds

            sample_md = """# ทดสอบพร็อพจากไดรฟ์
- target_minutes: `1`

## Chapter 1: ห้องเรียน [bgm=tense_clock]

### SHOT [id=ch01_s01 | template=prop_closeup | bg=classroom_day | speaker=pete | chars=pete:neutral@left | props=gold_trophy,exam_ticket,countdown_calendar | bgm=tense_clock | sfx=none]
[pete|dialogue|neutral] ถ้วยรางวัลกับบัตรเข้าสอบอยู่ในมือแล้ว
"""

            with (
                mock.patch.dict("os.environ", {"MODE12_GAS_URL": "https://gas.example/exec"}, clear=False),
                mock.patch.object(dds, "list_visual_bank_images", side_effect=_fake_list),
                mock.patch.object(dds, "download_visual_bank_image", side_effect=_fake_dl),
            ):
                prereg = rm12._preregister_drive_props(manifest, td_root)
                self.assertEqual(set(prereg), {"gold_trophy", "unused_umbrella", "exam_ticket"})
                # No downloads during preregister
                self.assertEqual(dl_calls, [])

                # Parser preserves both newly pre-registered Drive props instead of stripping them
                bible = sw12.parse_script_markdown(sample_md, manifest=manifest)
                shot_props = bible["chapters"][0]["shots"][0]["props"]
                self.assertEqual(shot_props, ["gold_trophy", "exam_ticket", "countdown_calendar"])

                # _ensure_missing_props downloads ONLY referenced missing Drive props (NOT unused_umbrella!)
                hydrated = rm12._ensure_missing_props(bible, manifest, td_root)

            self.assertEqual(hydrated, ["gold_trophy", "exam_ticket"])
            self.assertEqual(dl_calls, [("fid_trophy", "gold_trophy.png"), ("fid_ticket", "exam_ticket.png")])
            self.assertTrue((td_root / "props" / "gold_trophy.png").is_file())
            self.assertTrue((td_root / "props" / "exam_ticket.png").is_file())
            self.assertFalse((td_root / "props" / "unused_umbrella.png").is_file())

            prop_map = {p["id"]: p for p in manifest["props"]}
            self.assertEqual(prop_map["gold_trophy"]["path"], "props/gold_trophy.png")
            self.assertEqual(prop_map["gold_trophy"]["source"], "drive_04_props")
            self.assertEqual(prop_map["exam_ticket"]["path"], "props/exam_ticket.png")
            self.assertNotIn("unused_umbrella", prop_map)

    def test_prop_closeup_subline_leaves_zero_dangling_thai_marks_before_ellipsis(self) -> None:
        dangling_re = re.compile(r"[\u0E31\u0E34-\u0E3A\u0E47-\u0E4Eเแโใไ]…$")

        # Case 1: Long continuous Thai string where char index 56 lands on leading vowel `เ`
        prefix_55 = "ก" * 55
        shot_leading_vowel = {
            "shot_id": "ch01_s01",
            "template": "prop_closeup",
            "props": ["exam_score_sheet"],
            "lines": [{"speaker": "narrator", "text": f"{prefix_55}เวลาสอบจริงกำลังจะมาถึงแล้ว"}],
        }
        cap1 = sr12.derive_dynamic_prop_caption(shot_leading_vowel)
        self.assertTrue(cap1["subline"].endswith("…"))
        self.assertIsNone(dangling_re.search(cap1["subline"]), f"Dangling Thai mark in {cap1['subline']!r}")
        self.assertEqual(cap1["subline"], f"{prefix_55}…")

        # Case 2: Long continuous Thai string where char index 56 lands on tone/combining vowel (`ั้` / `ี` / `่`)
        prefix_54 = "ข" * 54
        shot_combining = {
            "shot_id": "ch01_s02",
            "template": "prop_closeup",
            "props": ["countdown_calendar"],
            "lines": [{"speaker": "narrator", "text": f"{prefix_54}ตั้นคะแนนรอบสุดท้ายก่อนสอบ"}],
        }
        cap2 = sr12.derive_dynamic_prop_caption(shot_combining)
        self.assertTrue(cap2["subline"].endswith("…"))
        self.assertIsNone(dangling_re.search(cap2["subline"]), f"Dangling Thai mark in {cap2['subline']!r}")

        # Case 3: Breaks cleanly at last space in cut[14:] and strips any trailing combining mark before ellipsis
        shot_spaced = {
            "shot_id": "ch01_s03",
            "template": "prop_closeup",
            "props": ["alarm_clock"],
            "lines": [
                {
                    "speaker": "narrator",
                    "text": "คืนนี้พีทเปิดโคมไฟอ่านข้อสอบเก่าอย่างตั้งใจมาก เป้าหมายชัดเจนเกินร้อยคะแนนเต็มแน่นอน",
                }
            ],
        }
        cap3 = sr12.derive_dynamic_prop_caption(shot_spaced)
        self.assertTrue(cap3["subline"].endswith("…"))
        self.assertLessEqual(len(cap3["subline"]), 57)
        self.assertIsNone(dangling_re.search(cap3["subline"]), f"Dangling Thai mark in {cap3['subline']!r}")

        # Case 4: Strings between 47 and 56 chars are NO LONGER truncated prematurely
        text_52 = "พีทกางชีตสรุปแคลคูลัสเต็มโต๊ะเตรียมลุยคืนนี้แบบเต็มที่"
        self.assertGreater(len(text_52), 46)
        self.assertLessEqual(len(text_52), 56)
        cap4 = sr12.derive_dynamic_prop_caption(
            {"shot_id": "ch01_s04", "template": "prop_closeup", "props": ["stack_books"], "lines": [{"speaker": "narrator", "text": text_52}]}
        )
        self.assertEqual(cap4["subline"], text_52)
        self.assertNotIn("…", cap4["subline"])


if __name__ == "__main__":
    unittest.main()
