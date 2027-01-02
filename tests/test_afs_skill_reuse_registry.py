"""Unit tests for AFS Mode 12 Creation-vs-Skill-Reuse Room Registry & QC Weight Ledger."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Sequence

from PIL import Image

from engine.cutout_drama import scene_renderer as sr12
from engine.cutout_drama import skill_reuse_registry as srr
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

            # Direct lookup helper works cleanly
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

            # Charon passes twice (+2.0), Orus passes once (+1.0), Puck fails 3 times (-1.5 -> quarantined)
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
            # Puck (-1.5) is quarantined out; Charon (2.0) > Orus (1.0) > Fenrir (0.0)
            self.assertEqual(ranked, ["Charon", "Orus", "Fenrir"])


if __name__ == "__main__":
    unittest.main()
