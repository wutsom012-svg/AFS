#!/usr/bin/env python3
"""Unit tests for all 5 Mode 12 S02 EP1 forensic polish fixes."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from PIL import Image

from engine.cutout_drama import audio_mixer as am12
from engine.cutout_drama import scene_renderer as sr12
from engine.cutout_drama import story_writer as sw12
from engine.cutout_drama import visual_director as vd12


class TestMode12ForensicEp1Polish(unittest.TestCase):
    def test_fix1_female_news_anchor_aliases_and_thai_polite_narration(self) -> None:
        # All aliases must resolve strictly to female news_anchor / Kore
        for alias in ("news_anchor", "anchor", "news", "reporter", "ผู้ประกาศข่าว"):
            spk, voice = am12.resolve_line_speaker_and_voice(alias, line_type="narration", text="รายงานข่าวด่วน")
            self.assertEqual(spk, "news_anchor", alias)
            self.assertEqual(voice, "Kore", alias)

            bound = am12.bind_line_voice_state(
                {"speaker": alias, "type": "narration", "text": "รายงานข่าวด่วน"}
            )
            self.assertEqual(bound["speaker"], "news_anchor", alias)
            self.assertEqual(bound["voice_id"], "Kore", alias)
            self.assertEqual(bound["expected_gender"], "female", alias)

        # Any narration line ending with Thai female polite particles -> Kore (never Puck)
        for line_txt in (
            "สวัสดีค่ะ",
            "ข่าวด่วนเศรษฐกิจเช้านี้ค่ะ",
            "ติดตามชมกันต่อนะคะ",
        ):
            spk, voice = am12.resolve_line_speaker_and_voice("narrator", line_type="narration", text=line_txt)
            self.assertEqual(spk, "news_anchor", line_txt)
            self.assertEqual(voice, "Kore", line_txt)
            bound = am12.bind_line_voice_state(
                {"speaker": "narrator", "type": "narration", "text": line_txt}
            )
            self.assertEqual(bound["voice_id"], "Kore", line_txt)
            self.assertEqual(bound["expected_gender"], "female", line_txt)
            self.assertNotEqual(bound["voice_id"], "Puck", line_txt)

        # Cache key must include voice name and differ between Puck and Kore
        stem_kore, dig_kore = am12.compute_line_tts_cache_key("ch01_s01", 0, "Kore", "สวัสดีค่ะ")
        stem_puck, dig_puck = am12.compute_line_tts_cache_key("ch01_s01", 0, "Puck", "สวัสดีค่ะ")
        self.assertIn("kore", stem_kore.lower())
        self.assertNotEqual(dig_kore, dig_puck)

    def test_fix2_flux_positive_prompt_downgrade_and_v2_cache(self) -> None:
        safe = vd12.build_safe_flux_broll_prompt(
            "no Chinese signs, no Asian signage, no letters, no text, ceramic mug on desk"
        )
        low = safe.lower()
        for banned in ("no chinese signs", "no asian signage", "no letters", "no text"):
            self.assertNotIn(banned, low)
        self.assertIn("unbranded blank-surface", low)
        self.assertIn("soft warm bokeh interior wood background", low)
        self.assertIn("clean blank walls", low)

        # Text-heavy prompts / shot narration must downgrade cleanly instead of generating FLUX B-roll
        for trig in ("smartphone showing balance 147", "signed contract on table", "paper bill receipt", "glowing screen"):
            self.assertTrue(vd12.should_downgrade_flux_broll(trig), trig)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plan = {
                "director_meta": {"flux_insert_budget": 3},
                "shots": {
                    "ch01_s01": {
                        "visual_preset": "flux_insert",
                        "flux_prompt": "close up of smartphone screen showing balance 147 baht",
                    },
                    "ch01_s02": {
                        "visual_preset": "flux_insert",
                        "flux_prompt": "warm ceramic teacup on polished wooden table",
                    },
                },
            }
            bible = {
                "chapters": [
                    {
                        "chapter_id": 1,
                        "shots": [
                            {"shot_id": "ch01_s01", "bg": "uni_foodshop", "characters": [{"id": "pond_student"}]},
                            {"shot_id": "ch01_s02", "bg": "uni_foodshop", "characters": []},
                        ],
                    }
                ]
            }
            manifest = {"backgrounds": []}

            def fake_cf(prompt: str, dest: Path, target_size=(1280, 720)) -> bool:
                Image.new("RGB", target_size, (40, 50, 60)).save(dest, format="JPEG")
                return True

            # Pre-seed stale unversioned JPG to prove it is never reused
            stale = root / "_flux_broll" / "flux_broll_ch01_s02.jpg"
            stale.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (1280, 720), (255, 0, 0)).save(stale, format="JPEG")

            ids = vd12.hydrate_flux_insert_broll(
                plan, bible, manifest, root, output_dir=root, flux_budget=3, cf_generate_fn=fake_cf
            )
            self.assertEqual(plan["shots"]["ch01_s01"]["visual_preset"], "close_up_punch")
            self.assertNotIn("flux_broll_id", plan["shots"]["ch01_s01"])
            self.assertEqual(len(ids), 1)
            self.assertTrue(ids[0].startswith("flux_broll_ch01_s02_v2_"))
            self.assertNotEqual(ids[0], "flux_broll_ch01_s02")

    def test_fix3_template_hides_comic_fx_over_broll_and_silhouette(self) -> None:
        tpl = sr12.TEMPLATE_PATH.read_text(encoding="utf-8")
        self.assertIn("fluxOpacity > 0.05", tpl)
        self.assertIn("activeTpl === 'flux_insert' || activeTpl === 'silhouette_mystery'", tpl)
        self.assertIn("activePreset === 'flux_insert' || activePreset === 'silhouette_mystery'", tpl)

    def test_fix4_auto_inject_dialogue_speakers_on_screen(self) -> None:
        shot = {
            "shot_id": "ch02_s05",
            "template": "two_shot_dialogue",
            "characters": [{"id": "pond_student", "emotion": "neutral", "slot": "left"}],
            "lines": [
                {"speaker": "pond_student", "type": "dialogue", "text": "มิ้นต์ครับ", "emotion": "neutral"},
                {"speaker": "mint", "type": "dialogue", "text": "มีอะไรเหรอคะพี่ปอนด์", "emotion": "happy"},
                {"speaker": "news_anchor", "type": "dialogue", "text": "ข่าวแทรกค่ะ", "emotion": "neutral"},
            ],
        }
        sw12.auto_inject_dialogue_speakers(shot, max_actors=2)
        ids = [c["id"] for c in shot["characters"]]
        self.assertIn("pond_student", ids)
        self.assertIn("mint", ids)
        self.assertNotIn("news_anchor", ids)
        self.assertLessEqual(len(ids), 2)

        # Also verified in scene_renderer.prepare_stage_chapter_payload
        ch_in = {"chapter_id": 1, "title": "test", "shots": [dict(shot, characters=[{"id": "pond_student", "emotion": "neutral", "slot": "left"}], start_sec=0.0, end_sec=6.0)]}
        ch_out = sr12.prepare_stage_chapter_payload(ch_in)
        out_ids = [c["id"] for c in ch_out["shots"][0]["characters"]]
        self.assertIn("mint", out_ids)
        self.assertNotIn("news_anchor", out_ids)

        # template.html must also render both actors in motion_stat_card when stat card is placeholder/absent
        tpl = sr12.TEMPLATE_PATH.read_text(encoding="utf-8")
        self.assertIn("if (isPlaceholderStat && chars.length >= 2)", tpl)

    def test_fix5_template_base_and_listener_emotion_guards(self) -> None:
        tpl = sr12.TEMPLATE_PATH.read_text(encoding="utf-8")
        self.assertIn("baseEmotions[ch.id] = explicitOnFirstCue || 'neutral';", tpl)
        self.assertIn("spkEmo === 'sad' || spkEmo === 'worried' || spkEmo === 'angry'", tpl)
        self.assertIn("listenerEmo === 'happy' || listenerEmo === 'laugh' || listenerEmo === 'smirk'", tpl)


if __name__ == "__main__":
    unittest.main()
