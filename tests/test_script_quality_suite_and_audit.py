#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SAMPLE_CLEAN_SCRIPT = """# Day 10/30: เปิดค่ายจังหวัดกับศึกจัดอันดับสดข้ามโรงเรียน
- mode: 12_cutout_longform_drama
> CAST: {"id": "jet", "name": "เจต", "gender": "male", "emotions": ["neutral", "smirk", "shock", "happy"]}
> CAST: {"id": "bank", "name": "แบงค์", "gender": "male", "emotions": ["neutral", "smirk", "shock", "happy"]}

## Chapter 1: สนามใหญ่ระดับจังหวัด [bgm=tense_clock]
### SHOT [id=ch01_s01 | template=paper_slam_montage | bg=classroom_day | speaker=narrator | chars=pete:shock@center | props=exam_score_sheet | bgm=tense_clock | sfx=paper_slam]
[narrator|narration|shock] เหลือเวลายี่สิบวันก่อนสอบจริง หอประชุมค่ายจังหวัดอัดแน่นด้วยตัวท็อปหกสิบคนจากยี่สิบโรงเรียน
[pete|dialogue|determined] วันนี้แหละจะได้รู้ว่าฝีมือพวกเราอยู่ตรงไหนของจังหวัด

### SHOT [id=ch01_s02 | template=two_shot_dialogue | bg=cafe_day | speaker=bank | chars=pete:serious@left,bank:smirk@right | props=hanging_id_tag | bgm=tense_clock | sfx=dun_dun]
[bank|dialogue|smirk] ตกใจล่ะสิพีท ที่เห็นฉันห้อยป้ายโควต้าผู้สนับสนุนเดินเข้ามาได้
[pete|dialogue|determined] ในห้องสอบป้ายโควต้ามันช่วยคิดเลขไม่ได้หรอกแบงค์

### SHOT [id=ch01_s03 | template=two_shot_dialogue | bg=street_day | speaker=ton | chars=pete:happy@left,ton:happy@right | props=stack_books | bgm=comedy_light | sfx=fanfare_ta_da]
[ton|dialogue|happy] เฮ้ย พีท คัมภีร์ช่างไฟกูมันของขลังระดับจังหวัดจริงๆ ว่ะ
"""


class TestScriptQualitySuiteAndRepoAudit(unittest.TestCase):
    def test_series_bible_exists_and_contains_core_and_recurring_cast(self):
        bible = ROOT / "engine" / "cutout_drama" / "series_bibles" / "S01_TCAS_30Days.md"
        self.assertTrue(bible.is_file())
        txt = bible.read_text(encoding="utf-8")
        for token in ("pete", "may", "ton", "kru_somchai", "mom", "jet", "tutor_nat", "bank", "Day 10", "bedroom_desk_night"):
            self.assertIn(token, txt)

    def test_script_critic_passes_clean_script_and_catches_bad_bg_and_long_tts(self):
        from engine.cutout_drama import script_quality_suite as sqs
        ok_res = sqs.audit_script_local(SAMPLE_CLEAN_SCRIPT)
        self.assertTrue(ok_res["passed"])
        bad_script = SAMPLE_CLEAN_SCRIPT.replace("bg=cafe_day", "bg=mars_spaceship_99").replace(
            "วันนี้แหละจะได้รู้ว่าฝีมือพวกเราอยู่ตรงไหนของจังหวัด",
            "ทดสอบ-คำไทยยาวมาก " + ("ก" * 240),
        )
        bad_res = sqs.audit_script_local(bad_script)
        self.assertFalse(bad_res["passed"])
        gates = {it["gate"] for it in bad_res["issues"]}
        self.assertIn("asset_tags", gates)
        self.assertIn("tts_prosody", gates)

    def test_viewer_hook_simulator_and_repurposer(self):
        from engine.cutout_drama import script_quality_suite as sqs
        sim = sqs.simulate_5_viewer_hooks(SAMPLE_CLEAN_SCRIPT, use_llm=False)
        self.assertEqual(len(sim["personas"]), 5)
        pack = sqs.repurpose_episode_pack(SAMPLE_CLEAN_SCRIPT, use_llm=False)
        self.assertEqual(len(pack["ab_titles"]), 3)
        self.assertGreaterEqual(len(pack["shorts_cuts"]), 3)
        self.assertEqual(len(pack["pinned_comments"]), 2)

    def test_repo_audit_zero_deprecated_25_tts_and_workflows_lock_paid_image_false(self):
        for folder in (ROOT / "engine", ROOT / "scripts"):
            for pyf in folder.rglob("*.py"):
                self.assertNotIn("gemini-2.5-flash-preview-tts", pyf.read_text(encoding="utf-8", errors="ignore"))
        for wf in (ROOT / ".github" / "workflows").glob("*.yml"):
            self.assertIsNone(re.search(r"USE_PAID_IMAGE:\s*['\"]?true['\"]?", wf.read_text(encoding="utf-8", errors="ignore"), re.I))


if __name__ == "__main__":
    unittest.main()
