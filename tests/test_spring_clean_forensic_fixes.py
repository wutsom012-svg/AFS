#!/usr/bin/env python3
"""Unit tests for Repo Spring Clean, Mode 06/07 forensic layout & anti-blank fixes, and Mode 12 Story_Queue & dual-schema fixes."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import asset_scene_director as asd  # noqa: E402
import dharma_hyperframes_engine as dhe  # noqa: E402
import drive_asset_bank as dab  # noqa: E402
import thai_tts_normalizer as ttn  # noqa: E402
from engine.cutout_drama import DEFAULT_MANIFEST_PATH  # noqa: E402
from engine.cutout_drama import audio_mixer as am12  # noqa: E402
from engine.cutout_drama import run_mode12 as rm12  # noqa: E402
from engine.cutout_drama import scene_renderer as sr12  # noqa: E402
from engine.cutout_drama import story_queue as sq12  # noqa: E402
from engine.cutout_drama import story_writer as sw12  # noqa: E402


class TestRepoSpringCleanCanonicalSprites(unittest.TestCase):
    def test_legacy_duplicate_asset_folders_removed(self) -> None:
        for legacy in ("assets/dharma_rigs", "assets/chars/dharma", "assets/rigs", "assets/sfx", "assets/characters", "assets/cutout_drama/characters"):
            self.assertFalse((ROOT / legacy).exists(), f"Legacy/duplicate folder must be removed: {legacy}")

    def test_canonical_sprite_folders_and_zero_broken_catalog_refs(self) -> None:
        # Mode 06 canonical sprites
        for fn in ("m06_nen_neutral.png", "m06_nen_talk.png", "m06_monk_neutral.png", "m06_monk_talk.png"):
            p = ROOT / "assets" / "sprites" / "m06" / fn
            self.assertTrue(p.is_file() and p.stat().st_size > 10_000, f"Missing Mode 06 sprite: {p}")
            with Image.open(p) as im:
                self.assertEqual(im.convert("RGBA").getpixel((0, 0))[3], 0)

        # Mode 07 canonical sprites
        for fn in ("m07_pao_neutral.png", "m07_pao_talk.png", "m07_khao_neutral.png", "m07_khao_talk.png", "ton.png", "friend.png"):
            p = ROOT / "assets" / "sprites" / "m07" / fn
            self.assertTrue(p.is_file() and p.stat().st_size > 10_000, f"Missing Mode 07 sprite: {p}")

        # Mode 12 canonical sprites (including mom)
        for cid, emo in (("pete", "neutral"), ("may", "neutral"), ("ton", "neutral"), ("kru_somchai", "neutral"), ("mom", "neutral"), ("mom", "happy"), ("mom", "worried")):
            p = ROOT / "assets" / "sprites" / "m12" / cid / f"{emo}.png"
            self.assertTrue(p.is_file() and p.stat().st_size > 10_000, f"Missing Mode 12 sprite: {p}")

        # Asset catalog has ZERO broken local_path references
        cat_path = ROOT / "assets" / "asset_catalog.json"
        self.assertTrue(cat_path.is_file())
        cat = json.loads(cat_path.read_text(encoding="utf-8"))
        for actor, poses in (cat.get("characters") or {}).items():
            for pose, info in poses.items():
                lp = str(info.get("local_path") or "")
                if lp:
                    self.assertTrue((ROOT / lp).is_file(), f"Broken character ref in asset_catalog.json: {actor}/{pose} -> {lp}")
        for grp in ("backgrounds", "props", "comic_fx"):
            for it in cat.get(grp) or []:
                lp = str(it.get("local_path") or "")
                if lp:
                    self.assertTrue((ROOT / lp).is_file(), f"Broken {grp} ref in asset_catalog.json: {lp}")

        # Audio kit kept strictly under assets/audio/bgm and assets/audio/sfx
        self.assertTrue((ROOT / "assets" / "audio" / "bgm").is_dir())
        self.assertTrue((ROOT / "assets" / "audio" / "sfx").is_dir())


class TestMode06AntiBlankAndLayout(unittest.TestCase):
    def test_mode06_nen_dharma_walk_embeds_base64_and_anti_blank_guard(self) -> None:
        self.assertIn("NEN_DHARMA_WALK", dhe._V95_TON_ALLOWED_MODES)
        self.assertTrue(dhe._is_walk_2d_mode("NEN_DHARMA_WALK"))

        with mock.patch.dict(os.environ, {"STORY_MODE": "NEN_DHARMA_WALK", "MODE_CODE": "06", "DISABLE_2D_CUTOUT_CHARS": "false"}):
            cmap = json.loads(dhe._load_character_png_map_json("NEN_DHARMA_WALK"))
            for key in ("m06_nen_neutral", "m06_nen_talk", "m06_monk_neutral", "m06_monk_talk", "nen", "dharma", "monk"):
                self.assertIn(key, cmap, f"Missing embedded base64 sprite key: {key}")
                self.assertTrue(cmap[key].startswith("data:image/png;base64,"))
                self.assertGreater(len(cmap[key]), 5000)

            html_doc = dhe.build_hyperframes_html(
                script={"title": "ทดสอบเณรน้อยกับพี่ธรรม"},
                timeline_scenes=[
                    {
                        "id": 1,
                        "start": 0.0,
                        "dur": 4.0,
                        "mood": "calm",
                        "speaker": "nen",
                        "speaker_name": "เณรน้อย",
                        "shots": ["./assets/bg_01_s01.png"],
                        "subtitles": [{"s": 0.0, "e": 3.5, "text": "หลวงพี่ครับ ทำไมคนเราถึงชอบกังวล"}],
                    }
                ],
                total_dur=4.0,
                mode_key="NEN_DHARMA_WALK",
                has_local_fonts=False,
            )
            self.assertNotIn("__CHAR_PNG_MAP__", html_doc)
            self.assertIn('data-expect-characters="true"', html_doc)
            self.assertIn("data:image/png;base64,", html_doc)
            self.assertIn('modeStr.includes("WALK") || modeStr.includes("NEN")', html_doc)
            # Zero overlap layout: characters above subtitle dock (bottom: 206px > bottom: 80px)
            self.assertIn("bottom: 206px !important;", html_doc)
            self.assertIn("bottom: 80px !important;", html_doc)
            self.assertIn("width: 88% !important;", html_doc)
            self.assertIn("align-self: flex-start !important;", html_doc)

        # Hard DOM & render assertion in hf_render_runner.mjs
        runner_src = (SCRIPTS_DIR / "hf_render_runner.mjs").read_text(encoding="utf-8")
        self.assertIn("naturalWidth === 0", runner_src)
        self.assertIn("getBoundingClientRect", runner_src)
        self.assertIn("[Anti-Blank Guard]", runner_src)


class TestMode07LayoutSpeakerPillAndConsistency(unittest.TestCase):
    def test_mode07_non_overlapping_layout_docked_speaker_pill_and_monk_robe(self) -> None:
        catalog = dab.build_asset_catalog(out_path=None)

        # Character consistency: พี่ธรรม speaking monk speech ('โยม') MUST resolve proper Buddhist monk robe PNG
        self.assertTrue(asd._scene_has_monk_speech("โยมลองวางความกังวลลงก่อนนะ"))
        self.assertFalse(asd._scene_has_monk_speech("เฮ้ย เปา กาแฟเย็นแก้วนึง"))
        monk_path = asd._resolve_shadian_actor_sprite("dharma", "idle", catalog, monk_speech=True)
        self.assertIsNotNone(monk_path)
        self.assertEqual(monk_path.name, "m06_monk_neutral.png")
        self.assertEqual(monk_path.parent.name, "m06")

        # Verify Mode 07 HTML layout rules in source
        src = (SCRIPTS_DIR / "asset_scene_director.py").read_text(encoding="utf-8")
        self.assertIn("bottom:118px;", src)
        self.assertIn("width:88%;", src)
        self.assertIn("bottom:260px;", src)
        self.assertIn('id="subtitle-dock"', src)
        self.assertIn('id="active-speaker-pill"', src)
        self.assertIn("align-self:flex-start;", src)
        self.assertIn('data-expect-characters="true"', src)
        self.assertNotIn("bottom:24.5%;", src)


class TestMode12SchemaQueueAndTTSFixes(unittest.TestCase):
    def test_tgat_tpat_tcas_normalization(self) -> None:
        out_anime = ttn.normalize_for_tts("เตรียมสอบ TGAT กับ TPAT และ TCAS รอบแรก", mode="ANIME")
        self.assertIn("ทีแกท", out_anime)
        self.assertIn("ทีแพท", out_anime)
        self.assertIn("ทีแคส", out_anime)
        self.assertNotIn("TGAT", out_anime)
        self.assertNotIn("TPAT", out_anime)
        self.assertNotIn("TCAS", out_anime)

        out_dharma = ttn.normalize_for_tts("ข้อสอบ TGAT/TPAT และ TCAS", mode="DHARMA")
        self.assertIn("ทีแกท", out_dharma)
        self.assertIn("ทีแพท", out_dharma)
        self.assertIn("ทีแคส", out_dharma)

    def test_dual_schema_tag_and_slam_plus_s01_day01_full_parse_and_sfx(self) -> None:
        # 1) Dual-schema > TAG:
        t1 = sw12.normalize_hanging_tag({"label": "ครูสมชาย", "sub": "ครูประจำชั้น ม.6/2"})
        self.assertEqual(t1["title"], "ครูสมชาย")
        self.assertEqual(t1["subtitle"], "ครูประจำชั้น ม.6/2")
        self.assertTrue(t1["badge"])

        t2 = sw12.normalize_hanging_tag({"badge": "DAY 30", "title": "พีท", "subtitle": "เป้าหมาย TGAT", "footer": "สู้!"})
        self.assertEqual(t2["badge"], "DAY 30")
        self.assertEqual(t2["title"], "พีท")
        self.assertEqual(t2["subtitle"], "เป้าหมาย TGAT")
        self.assertEqual(t2["footer"], "สู้!")

        # 2) Dual-schema > SLAM:
        s1 = sw12.normalize_slam_papers(["38/100", "เหลือ 29 วัน", "สอบย่อยด่วน!"])
        self.assertEqual([x["score"] for x in s1], ["38/100", "เหลือ 29 วัน", "สอบย่อยด่วน!"])

        s2 = sw12.normalize_slam_papers([{"label": "TGAT1", "score": "42 -> 88"}])
        self.assertEqual(s2, [{"label": "TGAT1", "score": "42 -> 88"}])

        # 3) Full S01_DAY01-style markdown with UTF-8 BOM, > TAG: {label, sub}, > SLAM: [...],
        # bg=street_day, mom cast, and all 7 inline [sfx=...] stingers
        sample_md = "\ufeff" + """# Day 1/30: ตื่นมาในห้องสอบจำลองที่เวลาเริ่มนับถอยหลัง

- mode: `12_cutout_longform_drama`
- series_id: `series_01_tcas_30days`
- target_minutes: `8`

## Chapter 1: เสียงกริ่งที่ดึงผมกลับมา [bgm=tense_clock]

### SHOT [id=ch01_s01 | template=hanging_profile_card | bg=classroom_day | speaker=kru_somchai | chars=kru_somchai:stern@center | props=exam_score_sheet | bgm=tense_clock | sfx=tag_slide]
> TAG: {"label": "ครูสมชาย", "sub": "ครูประจำชั้นและวิชาคณิตประยุกต์ ม.6/2"}
[narrator|narration|shock] เหลือเวลาสามสิบวันก่อนสอบ TGAT กับ TPAT [sfx=gasp_hit] [sfx=dun_dun]
[kru_somchai|dialogue|stern] เงียบได้แล้วทุกคน [sfx=pop_boing]

### SHOT [id=ch01_s02 | template=two_shot_dialogue | bg=street_day | speaker=may | chars=pete:worried@left,may:determined@right | props=stack_books | bgm=study_focus | sfx=none]
[narrator|narration|serious] ผมรีบเดินไปคุยกับเมย์หน้าโรงเรียน [sfx=record_scratch] [sfx=crickets]
[may|dialogue|shock] เกิดอะไรขึ้นเนี่ยพีท [sfx=sparkle_ding]

### SHOT [id=ch01_s03 | template=paper_slam_montage | bg=bedroom_desk_night | speaker=mom | chars=pete:tired@left,mom:happy@right | props=exam_score_sheet | bgm=warm_nostalgic | sfx=paper_slam]
> SLAM: ["38/100", "เหลือ 29 วัน", "สอบย่อยด่วน!"]
[mom|dialogue|happy] แม่ทอดไข่เจียวไว้ให้แล้วนะลูก [sfx=fanfare_ta_da]
"""
        manifest = sw12.load_manifest(DEFAULT_MANIFEST_PATH)
        bible = sw12.parse_script_markdown(sample_md, manifest=manifest)
        self.assertEqual(bible["title"], "Day 1/30: ตื่นมาในห้องสอบจำลองที่เวลาเริ่มนับถอยหลัง")
        self.assertEqual(bible["total_shots"], 3)

        sh1, sh2, sh3 = bible["chapters"][0]["shots"]
        self.assertEqual(sh1["hanging_tag"]["title"], "ครูสมชาย")
        self.assertEqual(sh1["hanging_tag"]["subtitle"], "ครูประจำชั้นและวิชาคณิตประยุกต์ ม.6/2")
        self.assertEqual(sh2["bg"], "street_day")
        self.assertEqual([x["score"] for x in sh3["slam_papers"]], ["38/100", "เหลือ 29 วัน", "สอบย่อยด่วน!"])

        # Verify all 7 inline SFX stingers fire cleanly during mix_chapter_audio with BGM + male narrator
        with tempfile.TemporaryDirectory() as td:
            ch_tl = am12.mix_chapter_audio(bible["chapters"][0], work_dir=Path(td), allow_offline_fallback=True, use_line_cache=False)
            fired = {ev["sfx"] for ev in ch_tl["sfx_events"]}
            for req_sfx in ("gasp_hit", "dun_dun", "pop_boing", "record_scratch", "crickets", "sparkle_ding", "fanfare_ta_da"):
                self.assertIn(req_sfx, fired, f"Inline SFX not fired: {req_sfx}")
            self.assertEqual(am12.GEMINI_VOICE_CAST["narrator"]["gender"], "male")
            self.assertEqual(am12.GEMINI_VOICE_CAST["mom"]["gender"], "female")

        # Verify strict preload guard & manifest URL resolution for mom + street_day
        urls = sr12._collect_chapter_asset_urls(bible["chapters"][0], manifest, "file:///tmp/assets/cutout_drama")
        self.assertTrue(any("street_day.png" in u for u in urls))
        self.assertTrue(any("sprites/m12/mom/happy.png" in u for u in urls))

    def test_story_queue_parsing_and_auto_full_ingestion_plus_status_update(self) -> None:
        tsv = (
            "EP_ID\tSeries_Group\tStory_Mode\tDay_No\tTarget_Minutes\tTopic\tStatus\tScript_Link\n"
            "S01_DAY00\tS01\tSERIAL\t0\t8\tDone EP\tRENDERED\thttps://docs.google.com/document/d/1aaaaaaaaaaaaaaaaaaaa/edit\n"
            "S01_DAY01\tS01_TCAS_30Days\tSERIAL\t1\t8\tDay 1/30\tSCRIPT_READY\thttps://docs.google.com/document/d/1VrzbeDXLRRUc-w7Qc1jYszvooN29AiknOv4lH8q5iaI/edit\n"
        )
        rows = sq12.parse_tsv_queue_rows(tsv)
        ready = sq12.find_first_script_ready(rows)
        self.assertIsNotNone(ready)
        self.assertEqual(ready["EP_ID"], "S01_DAY01")
        self.assertEqual(sq12.extract_google_doc_id(ready["Script_Link"]), "1VrzbeDXLRRUc-w7Qc1jYszvooN29AiknOv4lH8q5iaI")

        # Verify run_pipeline(mode="auto_full") pulls queue entry and calls mark_story_rendered
        fake_entry = {
            "source": "gas_native",
            "spreadsheet_id": sq12.DEFAULT_MODE12_QUEUE_SHEET_ID,
            "sheet_name": "Story_Queue",
            "row_index": 2,
            "ep_id": "S01_DAY01",
            "day_no": "1",
            "target_minutes": 8,
            "topic": "Day 1/30: ตื่นมาในห้องสอบจำลอง",
            "status": "SCRIPT_READY",
            "script_link": "https://docs.google.com/document/d/1VrzbeDXLRRUc-w7Qc1jYszvooN29AiknOv4lH8q5iaI/edit",
            "script_md": (
                "# Day 1/30: ตื่นมาในห้องสอบจำลอง\n\n"
                "## Chapter 1: เริ่มต้น [bgm=tense_clock]\n\n"
                "### SHOT [id=ch01_s01 | template=eyelid_wakeup | bg=street_day | speaker=narrator | chars=pete:shock@center | props=exam_score_sheet | bgm=tense_clock | sfx=school_bell]\n"
                "[narrator|narration|shock] เสียงกริ่งดังขึ้นพร้อมคะแนนสอบ [sfx=gasp_hit]\n"
            ),
        }
        with tempfile.TemporaryDirectory() as td:
            fake_mp4 = Path(td) / "mode12_s01_day01.mp4"
            fake_mp4.write_bytes(b"mp4")
            with mock.patch.object(rm12, "fetch_next_ready_story", return_value=fake_entry) as m_pop, \
                 mock.patch.object(rm12, "render_all_chapters", return_value={"final_mp4": str(fake_mp4), "duration_sec": 12.0}) as m_ren, \
                 mock.patch.object(rm12, "mark_story_rendered", return_value=True) as m_mark:
                summary = rm12.run_pipeline(mode="auto_full", output_dir=td, deliver=False)
                m_pop.assert_called_once()
                m_ren.assert_called_once()
                m_mark.assert_called_once()
                self.assertEqual(summary["queue_entry"]["ep_id"], "S01_DAY01")
                self.assertTrue(summary["queue_status_updated"])
                self.assertIn("gasp_hit", summary["sfx_fired"])


if __name__ == "__main__":
    unittest.main()
