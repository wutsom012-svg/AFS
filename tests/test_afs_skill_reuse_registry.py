"""Unit tests for AFS Mode 12 Creation-vs-Skill-Reuse Room Registry, QC Weight Ledger & Pipeline Wiring."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Sequence
from unittest import mock

from PIL import Image

from engine.cutout_drama import run_mode12 as rm12
from engine.cutout_drama import scene_renderer as sr12
from engine.cutout_drama import skill_reuse_registry as srr
from engine.cutout_drama import story_writer as sw12
from scripts import render_3d_room as r3d


def _fake_renderer_factory(call_log: List[List[str]]):
    def _render(
        room_id: str,
        out_dir: Path,
        *,
        angles: Sequence[str],
        lighting: str = "day",
        width: int = 64,
        height: int = 36,
        **kwargs: Any,
    ) -> List[Dict[str, Any]]:
        call_log.append(list(angles))
        out_dir.mkdir(parents=True, exist_ok=True)
        out: List[Dict[str, Any]] = []
        for ang in angles:
            bg_name, fg_name = r3d.build_output_filenames(room_id, ang, lighting=lighting)
            bg_p = out_dir / bg_name
            fg_p = out_dir / fg_name
            Image.new("RGBA", (width, height), (242, 224, 198, 255)).save(bg_p, format="PNG")
            fg_im = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            fg_im.putpixel((width // 2, height - 1), (180, 120, 80, 255))
            fg_im.save(fg_p, format="PNG")
            out.append(r3d.validate_exported_pair(bg_p, fg_p, expected_size=(width, height)))
        return out

    return _render


class TestAfsSkillReuseRegistry(unittest.TestCase):
    def test_parse_3d_room_bg_spec(self) -> None:
        self.assertEqual(srr.parse_3d_room_bg_spec("uni_foodshop"), ("uni_foodshop", "wide", "day"))
        self.assertEqual(srr.parse_3d_room_bg_spec("uni_foodshop_warm_evening"), ("uni_foodshop", "wide", "warm_evening"))
        self.assertEqual(srr.parse_3d_room_bg_spec("uni_foodshop_ots_left"), ("uni_foodshop", "ots_left", "day"))
        self.assertEqual(
            srr.parse_3d_room_bg_spec("uni_foodshop_45deg_night"),
            ("uni_foodshop", "45deg", "night"),
        )
        self.assertEqual(srr.parse_3d_room_bg_spec("bg_uni_dorm_night"), ("uni_dorm", "wide", "night"))
        self.assertIsNone(srr.parse_3d_room_bg_spec("classroom_day"))
        self.assertIsNone(srr.parse_3d_room_bg_spec("cafe_day"))

    def test_room_registry_creation_then_skill_reuse_skips_playwright(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            out_dir = td_p / "backgrounds"
            reg_path = td_p / "room_registry.json"
            ledger_path = td_p / "qc_ledger.json"
            calls: List[List[str]] = []
            fake_render = _fake_renderer_factory(calls)

            # Round 1: Creation (renders both angles, weight 0.0 -> 0.5)
            r1 = srr.resolve_or_render_room(
                "uni_foodshop",
                out_dir,
                angles=("wide", "45deg"),
                lighting="warm_evening",
                width=64,
                height=36,
                registry_path=reg_path,
                ledger_path=ledger_path,
                renderer_fn=fake_render,
            )
            self.assertTrue(r1["playwright_called"])
            self.assertEqual(r1["created_count"], 2)
            self.assertEqual(r1["reused_count"], 0)
            self.assertEqual(calls, [["wide", "45deg"]])
            for rec in r1["exported"]:
                self.assertEqual(rec["status"], "created_and_verified")
                self.assertEqual(rec["weight_after"], 0.5)
                self.assertEqual(sr12.find_paired_fg_mask(Path(rec["bg"])), Path(rec["fg_mask"]))
                self.assertEqual(rec["fg_alpha_min"], 0)
                self.assertEqual(rec["fg_alpha_max"], 255)

            # Round 2: Skill Reuse (0 Playwright calls, weight 0.5 -> 1.5)
            r2 = srr.resolve_or_render_room(
                "uni_foodshop",
                out_dir,
                angles=("wide", "45deg"),
                lighting="warm_evening",
                width=64,
                height=36,
                registry_path=reg_path,
                ledger_path=ledger_path,
                renderer_fn=fake_render,
            )
            self.assertFalse(r2["playwright_called"])
            self.assertEqual(r2["created_count"], 0)
            self.assertEqual(r2["reused_count"], 2)
            self.assertEqual(len(calls), 1)
            for rec in r2["exported"]:
                self.assertEqual(rec["status"], "skipped_skill_reused")
                self.assertEqual(rec["weight_before"], 0.5)
                self.assertEqual(rec["weight_after"], 1.5)
                self.assertEqual(rec["reuse_count"], 1)

            hit = srr.lookup_verified_room_pair(
                "uni_foodshop",
                "wide",
                "warm_evening",
                expected_size=(64, 36),
                registry_path=reg_path,
            )
            self.assertIsNotNone(hit)
            assert hit is not None
            self.assertEqual(hit["weight"], 1.5)

    def test_room_registry_self_heals_missing_file_and_respects_force(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            out_dir = td_p / "backgrounds"
            reg_path = td_p / "room_registry.json"
            calls: List[List[str]] = []
            fake_render = _fake_renderer_factory(calls)

            r1 = srr.resolve_or_render_room(
                "uni_dorm",
                out_dir,
                angles=("wide", "ots_left"),
                lighting="day",
                width=64,
                height=36,
                registry_path=reg_path,
                renderer_fn=fake_render,
            )
            self.assertEqual(len(calls), 1)

            # Delete ONLY `ots_left` fg_mask -> registry must reuse `wide` and re-render ONLY `ots_left`
            Path(r1["exported"][1]["fg_mask"]).unlink()
            r2 = srr.resolve_or_render_room(
                "uni_dorm",
                out_dir,
                angles=("wide", "ots_left"),
                lighting="day",
                width=64,
                height=36,
                registry_path=reg_path,
                renderer_fn=fake_render,
            )
            self.assertTrue(r2["playwright_called"])
            self.assertEqual(r2["reused_count"], 1)
            self.assertEqual(r2["created_count"], 1)
            self.assertEqual(calls[-1], ["ots_left"])

            # force_rerender=True re-renders all requested angles
            r3 = srr.resolve_or_render_room(
                "uni_dorm",
                out_dir,
                angles=("wide",),
                lighting="day",
                width=64,
                height=36,
                registry_path=reg_path,
                force_rerender=True,
                renderer_fn=fake_render,
            )
            self.assertTrue(r3["playwright_called"])
            self.assertEqual(calls[-1], ["wide"])

    def test_qc_weight_ledger_tracks_pass_fail_quarantine_and_ranking(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ledger_path = Path(td) / "qc_weight_ledger.json"

            srr.record_qc_outcome(ledger_path, category="voice", item_id="Charon", passed=True, reason="p90_f0_ok")
            srr.record_qc_outcome(ledger_path, category="voice", item_id="Charon", passed=True, reason="p90_f0_ok")
            srr.record_qc_outcome(ledger_path, category="voice", item_id="Orus", passed=True, reason="p90_f0_ok")
            for _ in range(3):
                srr.record_qc_outcome(ledger_path, category="voice", item_id="Puck", passed=False, reason="pitch_spike")

            self.assertEqual(srr.get_qc_weight(ledger_path, category="voice", item_id="Charon"), 2.0)
            self.assertEqual(srr.get_qc_weight(ledger_path, category="voice", item_id="Puck"), -1.5)
            self.assertTrue(srr.is_quarantined(ledger_path, category="voice", item_id="Puck"))
            self.assertFalse(srr.is_quarantined(ledger_path, category="voice", item_id="Charon"))

            ranked = srr.rank_candidates_by_qc_weight(
                ledger_path,
                category="voice",
                candidate_ids=["Puck", "Fenrir", "Orus", "Charon"],
            )
            self.assertEqual(ranked, ["Charon", "Orus", "Fenrir"])

    def test_mode12_end_to_end_wiring_story_writer_and_run_mode12_priority0(self) -> None:
        # 1) story_writer accepts 3D Room Studio bg_ids natively without mapping to classroom_day
        manifest = {"backgrounds": [{"id": "classroom_day", "path": "backgrounds/classroom_day.png"}], "characters": [], "props": []}
        resolved_bg, was_fallback = sw12.resolve_background_id("uni_foodshop_ots_left_warm_evening", manifest, warn=False)
        self.assertEqual(resolved_bg, "uni_foodshop_ots_left_warm_evening")
        self.assertFalse(was_fallback)

        # 2) run_mode12._ensure_missing_backgrounds Priority 0 resolves BG + _fg_mask & reuses on Round 2
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            asset_root = td_p / "assets"
            (asset_root / "backgrounds").mkdir(parents=True, exist_ok=True)
            reg_path = td_p / "room_registry.json"
            ledger_path = td_p / "qc_ledger.json"
            calls: List[List[str]] = []
            fake_render = _fake_renderer_factory(calls)

            bible = {
                "chapters": [
                    {
                        "id": "ch01",
                        "shots": [
                            {"shot_id": "ch01_s01", "bg": "uni_foodshop_ots_left_warm_evening"},
                        ],
                    }
                ]
            }
            manifest_r1 = {"backgrounds": []}
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "AFS_ROOM_REGISTRY_PATH": str(reg_path),
                        "AFS_QC_LEDGER_PATH": str(ledger_path),
                    },
                    clear=False,
                ),
                mock.patch.object(r3d, "render_room_headless", side_effect=fake_render),
                mock.patch.object(rm12, "_effective_mode12_gas_url", return_value=""),
            ):
                resolved_r1 = rm12._ensure_missing_backgrounds(bible, manifest_r1, asset_root)
                self.assertIn("uni_foodshop_ots_left_warm_evening", resolved_r1)
                self.assertEqual(len(calls), 1)
                entry_r1 = manifest_r1["backgrounds"][0]
                self.assertEqual(entry_r1["source"], "room_studio_3d:created_and_verified")
                self.assertTrue((asset_root / entry_r1["path"]).is_file())
                self.assertTrue((asset_root / entry_r1["fg_mask_path"]).is_file())

                # Round 2: fresh manifest hits Skill Reuse cache with 0 new Playwright calls
                manifest_r2 = {"backgrounds": []}
                resolved_r2 = rm12._ensure_missing_backgrounds(bible, manifest_r2, asset_root)
                self.assertIn("uni_foodshop_ots_left_warm_evening", resolved_r2)
                self.assertEqual(len(calls), 1)
                entry_r2 = manifest_r2["backgrounds"][0]
                self.assertEqual(entry_r2["source"], "room_studio_3d:skipped_skill_reused")
                self.assertTrue((asset_root / entry_r2["fg_mask_path"]).is_file())


if __name__ == "__main__":
    unittest.main()
