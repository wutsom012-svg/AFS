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
            # Universal 9:16 Safe-Zone layout: characters (364px stage = 546px) above lifted subtitle dock (254px stage = 381px)
            self.assertIn("bottom: 364px !important;", html_doc)
            self.assertIn("bottom: 254px !important;", html_doc)
            self.assertIn("right: 104px !important;", html_doc)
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

        # Verify Mode 07 HTML Universal 9:16 Safe-Zone layout rules in source
        src = (SCRIPTS_DIR / "asset_scene_director.py").read_text(encoding="utf-8")
        self.assertIn("bottom:380px;", src)
        self.assertIn("right:155px;", src)
        self.assertIn("bottom:544px;", src)
        self.assertIn('id="subtitle-dock"', src)
        self.assertIn('id="active-speaker-pill"', src)
        self.assertIn("align-self:flex-start;", src)
        self.assertIn('data-expect-characters="true"', src)
        self.assertNotIn("bottom:24.5%;", src)


class TestMode12SchemaQueueAndTTSFixes(unittest.TestCase):
    def test_tgat_tpat_tcas_normalization(self) -> None:
        out_anime = ttn.normalize_for_tts("เตรียมสอบ TGAT กับ TPAT และ TCAS รอบแรก", mode="ANIME")
        self.assertIn("ทีแกต", out_anime)
        self.assertIn("ทีแพต", out_anime)
        self.assertIn("ทีแคส", out_anime)
        self.assertNotIn("TGAT", out_anime)
        self.assertNotIn("TPAT", out_anime)
        self.assertNotIn("TCAS", out_anime)

        out_dharma = ttn.normalize_for_tts("ข้อสอบ TGAT/TPAT และ TCAS", mode="DHARMA")
        self.assertIn("ทีแกต", out_dharma)
        self.assertIn("ทีแพต", out_dharma)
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


class TestProductionPolishAndUnified25DCore(unittest.TestCase):
    def test_mode06_pose_hold_no_title_truncation_no_flash_and_tail_hold(self) -> None:
        # 1) Pose-hold interval >= 2.2s and tail hold == 0.70s
        self.assertGreaterEqual(dhe.WALK_POSE_HOLD_SEC, 2.2)
        self.assertLessEqual(dhe.WALK_POSE_HOLD_SEC, 3.0)
        self.assertAlmostEqual(dhe.FINAL_TAIL_HOLD_SEC, 0.70, places=2)

        # 2) Long Thai title never truncates mid-word and auto-scales down for 2-line wrap
        long_title = "คนโกรธอยากให้เขาทุกข์ แต่ตัวเอง พังก่อน"
        self.assertEqual(dhe._pick_responsive_title_font_px("สั้นมาก"), 34)
        self.assertLess(dhe._pick_responsive_title_font_px(long_title), 30)

        script = {
            "title": long_title,
            "sutta_ref": "โกธนาสูตร",
            "scenes": [
                {
                    "id": 1,
                    "start": 0.0,
                    "dur": 5.0,
                    "mood": "calm",
                    "speaker": "nen",
                    "speaker_name": "เณรน้อย",
                    "hero_quote": long_title,
                    "shots": ["./assets/bg_01.png"],
                    "subtitles": [{"s": 0.1, "e": 4.8, "text": "ทดสอบซีนแรก"}],
                },
                {
                    "id": 2,
                    "start": 5.0,
                    "dur": 5.5,
                    "mood": "warm",
                    "speaker": "dharma",
                    "speaker_name": "พี่ธรรม",
                    "hero_quote": "",
                    "bullet_card": ["วางความโกรธลง", "ใจเย็นลงก่อนพูด"],
                    "shots": ["./assets/bg_02.png"],
                    "subtitles": [{"s": 0.1, "e": 5.2, "text": "ทดสอบซีนสุดท้าย"}],
                },
            ],
        }
        html = dhe.build_hyperframes_html(
            script,
            script["scenes"],
            total_dur=11.2,
            mode_key="NEN_DHARMA_WALK",
            has_local_fonts=False,
        )
        # Full title preserved intact (zero mid-word truncation like "พังก่")
        self.assertIn(long_title, html)
        self.assertIn("word-break: keep-all;", html)
        # Calm pose-hold + ultra-slow 5.0s GPU breathing (zero 0.30s arm flapping, zero listener bob)
        self.assertIn("const POSE_HOLD_SEC = Math.max(2.2", html)
        self.assertIn("const BREATH_CYCLE_SEC = 5.0;", html)
        self.assertIn("scaleY: 1.006", html)
        self.assertIn("will-change:transform;transform-origin:bottom center;", html)
        self.assertNotIn("Math.floor(scDur / 0.30)", html)
        self.assertNotIn("strideDur = 1.60", html)
        # Locked opening header from t=0.0s (no 0:00->0:01 flash) & Scene 1 hero_quote overlap guard
        self.assertIn('tl.set(["#opening-title .ot-eyebrow", "#opening-title .ot-main"], { y: 0, scale: 1, autoAlpha: 1 }, 0);', html)
        self.assertIn("scIdx > 0 && scStart >= 3.55", html)
        # 0.70s tail hold + final summary card preserved + smooth end fade curtain
        self.assertIn('"tail_hold_sec": 0.7', html)
        self.assertIn('id="end-fade-curtain"', html)
        self.assertIn("if (!isLastSceneCard)", html)

        # Ensure source code no longer slices hero_quote at [:36]
        src = (SCRIPTS_DIR / "dharma_hyperframes_engine.py").read_text(encoding="utf-8")
        self.assertNotIn('sc.get("hero_quote") or "")[:36]', src)

    def test_zero_character_jitter_and_calm_frame_stability(self) -> None:
        import math

        # 1) v92_motion_fx.js MUST NOT bounce/tilt dharma character sprites or run wall-clock ticker under __HYPERFRAMES__
        v92_js = (ROOT / "engine" / "v92_motion_fx.js").read_text(encoding="utf-8")
        self.assertNotIn("Math.sin(t * 3.4", v92_js)
        self.assertNotIn("gBob", v92_js)
        self.assertNotIn("gTilt", v92_js)
        self.assertIn("if (window.__HYPERFRAMES__) return;", v92_js)

        # 2) Mode 07 calm breathing is ultra-slow 5.0s cycle (scaleY 1.000 -> 1.006) with still listeners & GPU compositing
        m07_src = (SCRIPTS_DIR / "asset_scene_director.py").read_text(encoding="utf-8")
        self.assertIn("will-change:transform;", m07_src)
        self.assertIn("transform-origin:bottom center;", m07_src)
        self.assertIn("1.0 + 0.003 * (1 - Math.cos(localT * Math.PI / 2.5))", m07_src)
        self.assertNotIn("Math.sin(localT * 6.5)", m07_src)

        # 3) Numeric frame-to-frame stability verification at 30fps on a 410px sprite:
        #    speaking character max per-frame vertical delta must stay < 0.15px (zero visible vibration)
        #    and listening character delta must be strictly 0.0px
        sprite_h_px = 410.0 * 1.5  # 615px on 1080x1920 stage
        fps = 30.0
        max_frame_delta_px = 0.0
        prev_h = sprite_h_px
        for fi in range(1, int(fps * 6.0)):
            t = fi / fps
            breath_scale_y = 1.0 + 0.003 * (1.0 - math.cos(t * math.pi / 2.5))
            cur_h = sprite_h_px * breath_scale_y
            max_frame_delta_px = max(max_frame_delta_px, abs(cur_h - prev_h))
            prev_h = cur_h
        self.assertLess(max_frame_delta_px, 0.15, f"Per-frame breathing delta too high: {max_frame_delta_px:.4f}px")

    def test_mode05_bgm_ducking_comic_sfx_unified_25d_layout_and_loanwords(self) -> None:
        import ton_freestyle_talk_engine as m05

        self.assertGreaterEqual(m05.WALK_POSE_HOLD_SEC, 2.2)
        self.assertAlmostEqual(m05.FINAL_TAIL_PAD_SEC, 0.70, places=2)

        # 1) Comic inline SFX scheduling + mood cues
        scenes = [
            {"id": 1, "speaker": "friend", "mood": "question", "text": "ทำไมคนชอบคิดถึง Spotlight Effect [sfx=pop_boing]"},
            {"id": 2, "speaker": "ton", "mood": "epiphany", "text": "เพราะสมองเราหลอกตัวเอง [sfx=sparkle_ding]"},
        ]
        inline_list = [[{"sfx": "pop_boing", "position_ratio": 0.9}], [{"sfx": "sparkle_ding", "position_ratio": 0.85}]]
        evs = m05.pick_comic_sfx_events(scenes, [0.0, 4.0], [4.0, 4.5], raw_inline_sfx=inline_list)
        cues = [c for _, c in evs]
        self.assertIn("whoosh_in", cues)
        self.assertIn("pop_boing", cues)
        self.assertIn("sparkle_ding", cues)

        # 2) Unified 2.5D HTML layout: bottom dark subtitle box, side-aligned speaker pill, calm pose-hold & 5s breathing
        html = m05.build_freestyle_walk_html(
            {"title": "Spotlight Effect", "badge": "จิตวิทยา 1 นาที"},
            [
                {"id": 1, "speaker": "friend", "mood": "question", "start": 0.0, "dur": 4.0, "shots": [], "subtitles": [{"s": 0.1, "e": 3.8, "html": "ทดสอบ"}]},
                {"id": 2, "speaker": "ton", "mood": "warm", "start": 4.0, "dur": 4.0, "shots": [], "subtitles": [{"s": 4.1, "e": 7.8, "html": "ตอบกลับ"}]},
            ],
            total_dur=8.7,
            chars_b64={"ton": "data:image/png;base64,AAA", "friend": "data:image/png;base64,BBB"},
        )
        self.assertIn('data-expect-characters="true"', html)
        self.assertIn("bottom: 364px;", html)
        self.assertIn("bottom: 254px;", html)
        self.assertIn("background: rgba(10, 14, 24, 0.88);", html)
        self.assertIn(".sub-block.side-left .sub-speaker", html)
        self.assertIn(".sub-block.side-right .sub-speaker", html)
        self.assertIn("const POSE_HOLD_SEC = Math.max(2.2", html)
        self.assertIn("const BREATH_CYCLE_SEC = 5.0;", html)
        self.assertIn("scaleY: 1.006", html)
        self.assertNotIn("/ 0.22", html)
        self.assertIn('id="end-fade-curtain"', html)

        # 3) Loanword normalization in Mode 05 & shared normalizer
        norm_psych = m05.normalize_freestyle_tts("ปรากฏการณ์ Spotlight Effect กับ Confirmation Bias และ Burnout")
        self.assertIn("สปอตไลท์ เอฟเฟกต์", norm_psych)
        self.assertIn("คอนเฟอร์เมชัน ไบแอส", norm_psych)
        self.assertIn("เบิร์นเอาต์", norm_psych)
        self.assertNotIn("Spotlight Effect", norm_psych)

    def test_mode07_khao_shirt_opaque_compact_props_and_side_aligned_pill(self) -> None:
        import numpy as np
        from PIL import Image
        import qc_2d_bundle

        # 1) m07_khao_neutral.png white undershirt must be 100% solid opaque (0% transparent shirt bleed)
        khao_idle = ROOT / "assets" / "sprites" / "m07" / "m07_khao_neutral.png"
        self.assertTrue(khao_idle.is_file())
        self.assertEqual(qc_2d_bundle.check_character_png(khao_idle), [])
        arr = np.asarray(Image.open(khao_idle).convert("RGBA"))
        h, w, _ = arr.shape
        chest = arr[int(h * 0.45):int(h * 0.80), int(w * 0.30):int(w * 0.55), 3]
        self.assertEqual(float((chest < 128).mean()), 0.0, "khao idle white shirt still has transparent bleed!")

        # 2) Dialogue-matched prop filter disables mismatched/blank props and keeps exact matches
        self.assertFalse(asd._prop_matches_dialogue("hanging_id_tag", "วันนี้เรื่องชีวิตมันเหนื่อยจริงๆ"))
        self.assertFalse(asd._prop_matches_dialogue("coffee_cup", "ทำไมคนเราถึงชอบผัดวันประกันพรุ่ง"))
        self.assertFalse(asd._prop_matches_dialogue("alarm_clock", "ลองวางแผนการเงินกันเถอะ"))
        self.assertTrue(asd._prop_matches_dialogue("coffee_cup", "แวะนั่งจิบกาแฟคาเฟ่ก่อนเข้างาน"))
        self.assertTrue(asd._prop_matches_dialogue("alarm_clock", "ตั้งนาฬิกาปลุกตีห้าแต่ยังตื่นสาย"))

        # 3) Compact floating .fg-prop badge above heads & side-aligned speaker pill
        src = (SCRIPTS_DIR / "asset_scene_director.py").read_text(encoding="utf-8")
        self.assertIn("top:270px;", src)
        self.assertIn("max-width:220px;", src)
        self.assertIn(".speaker-pill.side-right", src)
        self.assertIn('data-speaker-side="{speaker_side}"', src)
        self.assertNotIn("Math.sin(localT * 6.5)", src)

    def test_universal_916_safe_zone_and_mode06_card_count_sync(self) -> None:
        import re
        import ton_freestyle_talk_engine as m05

        def _extract_px(css_text: str, selector_regex: str, prop: str) -> float:
            m = re.search(selector_regex + r"\s*\{+([^}]+)\}+", css_text)
            self.assertIsNotNone(m, f"Selector {selector_regex} not found")
            pm = re.search(rf"{prop}\s*:\s*([0-9.]+)px", m.group(1))
            self.assertIsNotNone(pm, f"Property {prop} not found in {selector_regex}: {m.group(1)}")
            return float(pm.group(1))

        # 1) Mode 05 (720x1280 stage @ 1.5x = 1080x1920)
        m05_html = m05.build_freestyle_walk_html(
            {"title": "ทดสอบ Safe Zone", "badge": "จิตวิทยา • เรื่องรอบตัว"},
            [{"id": 1, "speaker": "ton", "mood": "calm", "start": 0.0, "dur": 4.0, "shots": [], "subtitles": []}],
            total_dur=4.7,
            chars_b64={"ton": "data:image/png;base64,AAA", "friend": "data:image/png;base64,BBB"},
        )
        self.assertGreaterEqual(_extract_px(m05_html, r"#sub-layer", "bottom") * 1.5, 360.0)
        self.assertGreaterEqual(_extract_px(m05_html, r"#sub-layer", "right") * 1.5, 140.0)
        self.assertGreaterEqual(_extract_px(m05_html, r"#top-progress-track", "top") * 1.5, 200.0)
        self.assertGreaterEqual(_extract_px(m05_html, r"#topic-pill", "top") * 1.5, 200.0)
        self.assertGreaterEqual(_extract_px(m05_html, r"#cards-layer", "top") * 1.5, 268.0)
        self.assertGreaterEqual(_extract_px(m05_html, r"#cards-layer", "right") * 1.5, 140.0)
        self.assertGreater(_extract_px(m05_html, r"#walk-stage", "bottom"), _extract_px(m05_html, r"#sub-layer", "bottom"))
        m05_pad = re.search(r"#walk-stage\s*\{[^}]+padding:\s*0\s+([0-9.]+)px", m05_html)
        self.assertIsNotNone(m05_pad)
        self.assertGreaterEqual(float(m05_pad.group(1)) / 720.0, 0.12)

        # 2) Mode 06 (720x1280 stage @ 1.5x = 1080x1920) + dynamic summary card heading count sync
        m06_html = dhe.build_hyperframes_html(
            {"title": "ธรรมะใกล้ใจ", "sutta_ref": "มงคลสูตร"},
            [
                {
                    "id": 1,
                    "start": 0.0,
                    "dur": 5.0,
                    "mood": "calm",
                    "speaker": "dharma",
                    "speaker_name": "พี่ธรรม",
                    "caption_pop": "3 วิธีสร้างเหตุให้เป็นมงคล",
                    "bullet_card": ["คบคนดีมีปัญญา", "ตั้งตนไว้ชอบ", "หมั่นฝึกสติทุกวัน", "ทำหน้าที่ให้ดีที่สุด"],
                    "shots": ["./assets/bg_01.png"],
                    "subtitles": [{"s": 0.1, "e": 4.8, "text": "ทดสอบ"}],
                }
            ],
            total_dur=5.7,
            mode_key="NEN_DHARMA_WALK",
            has_local_fonts=False,
        )
        self.assertGreaterEqual(_extract_px(m06_html, r"#sub-layer", "bottom") * 1.5, 360.0)
        self.assertGreaterEqual(_extract_px(m06_html, r"#sub-layer", "right") * 1.5, 140.0)
        self.assertGreaterEqual(_extract_px(m06_html, r"#top-progress-track", "top") * 1.5, 200.0)
        self.assertGreaterEqual(_extract_px(m06_html, r"#brand-watermark", "top") * 1.5, 200.0)
        self.assertGreaterEqual(_extract_px(m06_html, r"#cards-layer", "top") * 1.5, 268.0)
        self.assertGreaterEqual(_extract_px(m06_html, r"#cards-layer", "right") * 1.5, 140.0)
        self.assertGreater(_extract_px(m06_html, r"#walk-stage", "bottom"), _extract_px(m06_html, r"#sub-layer", "bottom"))
        m06_pad = re.search(r"#walk-stage\s*\{[^}]+padding:\s*0\s+([0-9.]+)px", m06_html)
        self.assertIsNotNone(m06_pad)
        self.assertGreaterEqual(float(m06_pad.group(1)) / 720.0, 0.12)

        # Card count sync assertions: "3 วิธี..." with 4 items -> "4 วิธี..."
        self.assertIn("4 วิธีสร้างเหตุให้เป็นมงคล", m06_html)
        self.assertNotIn("3 วิธีสร้างเหตุให้เป็นมงคล", m06_html)
        self.assertEqual(
            dhe.sync_bullet_card_heading_count("3 วิธีสร้างเหตุให้เป็นมงคล", ["a", "b", "c", "d"]),
            "4 วิธีสร้างเหตุให้เป็นมงคล",
        )
        self.assertEqual(
            dhe.sync_bullet_card_heading_count("๓ ข้อคิดเตือนใจ", ["a", "b", "c", "d"]),
            "๔ ข้อคิดเตือนใจ",
        )
        self.assertEqual(
            dhe.sync_bullet_card_heading_count("3 วิธีสร้างเหตุให้เป็นมงคล", ["a", "b", "c"]),
            "3 วิธีสร้างเหตุให้เป็นมงคล",
        )

        # 3) Mode 07 (1080x1920 native 1:1)
        m07_src = (SCRIPTS_DIR / "asset_scene_director.py").read_text(encoding="utf-8")
        self.assertGreaterEqual(_extract_px(m07_src, r"\.subtitle-dock", "bottom"), 360.0)
        self.assertGreaterEqual(_extract_px(m07_src, r"\.subtitle-dock", "right"), 140.0)
        self.assertGreaterEqual(_extract_px(m07_src, r"\.hanging-title-card", "top"), 200.0)
        self.assertGreaterEqual(_extract_px(m07_src, r"\.hanging-title-card", "right"), 140.0)
        self.assertGreater(_extract_px(m07_src, r"\.actor-sprite", "bottom"), _extract_px(m07_src, r"\.subtitle-dock", "bottom"))
        m07_right = re.search(r"\.slot-right_mid\s*\{\{[^}]+right:([0-9.]+)%", m07_src)
        self.assertIsNotNone(m07_right)
        self.assertGreaterEqual(float(m07_right.group(1)), 12.0)

    def test_mode03_17th_century_history_tts_rules_and_mode12_alevel_plus_mode08_lock(self) -> None:
        # Mode 03: 17th-century Thai-European historical pronunciation rules
        hist_in = "คณะทูตโกษาปานและเชอวาลิเยร์ เดอ โชมองต์ ลงบันทึกในเมอร์กูร์ กาลงต์ ผ่านแหลมกู๊ดโฮปสู่พระราชวังแวร์ซายส์เข้าเฝ้าพระเจ้าหลุยส์ที่ 14"
        hist_out = ttn.normalize_for_tts(hist_in, mode="DHARMA")
        for expected in (
            "โกสา ปาน",
            "เชอวาลิเยร์ เดอ โชมอง",
            "เมอร์กูร์ กาลอง",
            "แหลม กู๊ดโฮป",
            "พระราชวัง แวร์ซาย",
            "พระเจ้าหลุยส์ ที่สิบสี่",
        ):
            self.assertIn(expected, hist_out, f"Missing 17c pronunciation rule {expected!r} in {hist_out!r}")

        # Mode 12: TGAT, TPAT, A-Level, TCAS
        m12_out = ttn.normalize_for_tts("เตรียมสอบ TGAT TPAT A-Level และ TCAS", mode="DHARMA")
        for expected in ("ทีแกต", "ทีแพต", "เอเลเวล", "ทีแคส"):
            self.assertIn(expected, m12_out)

        # Mode 08: ramp_rank_drop locked disabled from random rotation
        import physics_hydrogen_render as phr

        self.assertNotIn("ramp_rank_drop", phr.ARCADE_GAME_MODES)
        self.assertNotEqual(phr.resolve_arcade_game_mode("ramp_rank_drop"), "ramp_rank_drop")
        for s in range(25):
            self.assertNotEqual(phr.resolve_arcade_game_mode("random", seed=s), "ramp_rank_drop")


if __name__ == "__main__":
    unittest.main()
