# -*- coding: utf-8 -*-
"""Regression tests for Phase 2: TELEGRAM_ROUTES_JSON routing, Mode 05 styles, Mode 10 cleanup, and 4-channel watermarks."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import production_delivery as pd  # noqa: E402
import send_to_telegram as stg  # noqa: E402
import shared_media_core as smc  # noqa: E402
import system_health_check as shc  # noqa: E402


class _FakeResp:
    def __init__(self, status_code: int = 200, text: str = '{"ok": true}'):
        self.status_code = status_code
        self.text = text

    def json(self):
        return json.loads(self.text)


class TestTelegramRoutesAndPhase2(unittest.TestCase):
    def test_resolve_telegram_route_string_and_topic_object_and_fallback(self) -> None:
        routes = json.dumps(
            {
                "08": "-1009990008",
                "05": {"chat_id": "-1008880001", "thread_id": 12},
                "09": {"chat_id": "-1008880001", "message_thread_id": "27", "label": "Anime Room"},
                "default": {"chat_id": "-1007770000", "thread_id": 3},
            }
        )
        # Direct chat_id string route
        tok, cid, tid, lbl, matched = smc.resolve_telegram_route(
            "08", bot_token="BOT_A", chat_id="-100DEFAULT", routes_json=routes
        )
        self.assertTrue(matched)
        self.assertEqual(tok, "BOT_A")
        self.assertEqual(cid, "-1009990008")
        self.assertIsNone(tid)
        self.assertIn("08", lbl)

        # Forum Topics object route (single-digit normalization "5" -> "05")
        tok5, cid5, tid5, lbl5, matched5 = smc.resolve_telegram_route(
            "5", bot_token="BOT_A", chat_id="-100DEFAULT", routes_json=routes
        )
        self.assertTrue(matched5)
        self.assertEqual(cid5, "-1008880001")
        self.assertEqual(tid5, 12)
        self.assertIn("#topic:12", lbl5)

        # Custom label + message_thread_id string coercion
        _, cid9, tid9, lbl9, matched9 = smc.resolve_telegram_route(
            "09", bot_token="BOT_A", chat_id="-100DEFAULT", routes_json=routes
        )
        self.assertTrue(matched9)
        self.assertEqual(cid9, "-1008880001")
        self.assertEqual(tid9, 27)
        self.assertEqual(lbl9, "Anime Room")

        # Unmapped mode falls back to "default" route when present
        _, cid_def, tid_def, _, matched_def = smc.resolve_telegram_route(
            "03", bot_token="BOT_A", chat_id="-100DEFAULT", routes_json=routes
        )
        self.assertTrue(matched_def)
        self.assertEqual(cid_def, "-1007770000")
        self.assertEqual(tid_def, 3)

        # Empty or invalid JSON falls back cleanly to legacy TELEGRAM_CHAT_ID (zero breaking)
        for bad_raw in ("", "   ", "{not-json", "[]"):
            tok_f, cid_f, tid_f, _, matched_f = smc.resolve_telegram_route(
                "08", bot_token="BOT_A", chat_id="-100LEGACY", routes_json=bad_raw
            )
            self.assertFalse(matched_f)
            self.assertEqual(tok_f, "BOT_A")
            self.assertEqual(cid_f, "-100LEGACY")
            self.assertIsNone(tid_f)

    def test_telegram_senders_forward_message_thread_id(self) -> None:
        captured: list[tuple[str, dict]] = []

        def fake_post(url, data=None, files=None, timeout=None):
            captured.append((url, dict(data or {})))
            return _FakeResp(200)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            dummy_mp4 = td_p / "clip.mp4"
            dummy_mp4.write_bytes(b"\x00" * 64)
            dummy_jpg = td_p / "thumb.jpg"
            dummy_jpg.write_bytes(b"\xff\xd8\xff\xd9")
            dummy_txt = td_p / "caption.txt"
            dummy_txt.write_text("hello", encoding="utf-8")

            with mock.patch.object(smc.requests, "post", side_effect=fake_post), mock.patch.object(
                smc, "ffprobe_video_meta", return_value=(1080, 1920, 30)
            ), mock.patch.object(smc, "make_tg_thumbnail", return_value=None):
                self.assertTrue(
                    smc.send_telegram_video(
                        dummy_mp4, "cap", "BOT_T", "-100GRP", message_thread_id=42
                    )
                )
                self.assertTrue(
                    smc.send_telegram_photo(
                        dummy_jpg, "thumb", "BOT_T", "-100GRP", message_thread_id=42
                    )
                )
                self.assertTrue(
                    smc.send_telegram_document(
                        dummy_txt, "doc", "BOT_T", "-100GRP", message_thread_id=42
                    )
                )
                self.assertTrue(
                    smc.send_telegram_message(
                        "ping", "BOT_T", "-100GRP", message_thread_id=42
                    )
                )

        self.assertEqual(len(captured), 4)
        for endpoint, (url, payload) in zip(
            ("sendVideo", "sendPhoto", "sendDocument", "sendMessage"), captured
        ):
            self.assertIn(endpoint, url)
            self.assertEqual(payload["chat_id"], "-100GRP")
            self.assertEqual(payload["message_thread_id"], "42")

    def test_send_to_telegram_and_health_check_honor_routes_json(self) -> None:
        routes = json.dumps(
            {
                "08": {"chat_id": "-100PHYS", "thread_id": 88},
                "96": {"chat_id": "-100OPS", "thread_id": 96},
            }
        )
        with mock.patch.dict(
            os.environ,
            {
                "TELEGRAM_BOT_TOKEN": "BOT_MAIN",
                "TELEGRAM_CHAT_ID": "-100MAIN",
                "TELEGRAM_ROUTES_JSON": routes,
                "MODE_CODE": "08",
            },
            clear=False,
        ):
            tok, cid, lbl, tid = stg.resolve_destination_route()
            self.assertEqual(tok, "BOT_MAIN")
            self.assertEqual(cid, "-100PHYS")
            self.assertEqual(tid, 88)
            self.assertIn("08", lbl)

        posted: list[dict] = []

        def fake_hc_post(url, data=None, timeout=None):
            posted.append(dict(data or {}))
            return _FakeResp(200)

        with mock.patch.dict(
            os.environ,
            {
                "TELEGRAM_BOT_TOKEN": "BOT_MAIN",
                "TELEGRAM_CHAT_ID": "-100MAIN",
                "TELEGRAM_ROUTES_JSON": routes,
            },
            clear=False,
        ), mock.patch.object(shc.requests, "post", side_effect=fake_hc_post):
            ok = shc.send_health_report_telegram("Health OK")
        self.assertTrue(ok)
        self.assertEqual(posted[-1]["chat_id"], "-100OPS")
        self.assertEqual(posted[-1]["message_thread_id"], "96")

    def test_all_13_workflows_wire_telegram_routes_json(self) -> None:
        wfs = [
            "audiobook_factory.yml",
            "tripitaka_series.yml",
            "history_longform.yml",
            "english_dialogue_ab.yml",
            "psych_comedy_2d.yml",
            "dharma_friends_2d.yml",
            "shadian_2d_story.yml",
            "arcade_asmr_factory.yml",
            "auto_anime_factory.yml",
            "dharma_studio.yml",
            "11_thai_mv_shorts.yml",
            "auto_compilation.yml",
            "96_system_health_check.yml",
        ]
        for name in wfs:
            p = ROOT / ".github" / "workflows" / name
            txt = p.read_text(encoding="utf-8")
            self.assertIn(
                "TELEGRAM_ROUTES_JSON: ${{ secrets.TELEGRAM_ROUTES_JSON }}",
                txt,
                f"Missing TELEGRAM_ROUTES_JSON env wiring in {name}",
            )
            parsed = yaml.safe_load(txt)
            self.assertIsInstance(parsed, dict, f"Invalid YAML in {name}")

    def test_mode05_has_3_ton_friend_styles_and_mode10_trimmed_to_3_dharma_modes(self) -> None:
        wf05 = yaml.safe_load((ROOT / ".github" / "workflows" / "psych_comedy_2d.yml").read_text(encoding="utf-8"))
        on05 = wf05.get("on") or wf05.get(True) or {}
        inputs05 = on05["workflow_dispatch"]["inputs"]
        self.assertLessEqual(len(inputs05), 10)
        self.assertIn("visual_style", inputs05)
        opts05 = inputs05["visual_style"]["options"]
        self.assertEqual(len(opts05), 3)
        self.assertTrue(any("ฟรีสไตล์" in o for o in opts05))
        self.assertTrue(any("เดินคุย 2D นุ่มนวล" in o for o in opts05))
        self.assertTrue(any("คอมิก 2D ตึกสั่น" in o for o in opts05))

        wf10_txt = (ROOT / ".github" / "workflows" / "dharma_studio.yml").read_text(encoding="utf-8")
        wf10 = yaml.safe_load(wf10_txt)
        on10 = wf10.get("on") or wf10.get(True) or {}
        inputs10 = on10["workflow_dispatch"]["inputs"]
        self.assertLessEqual(len(inputs10), 10)
        # Google Sheets trigger compatibility keys preserved
        for req_key in ("ep_query", "custom_prompt", "story_mode", "execution_stage", "script_source"):
            self.assertIn(req_key, inputs10)
        opts10 = inputs10["story_mode"]["options"]
        self.assertEqual(
            opts10,
            [
                "🪷 ธรรมะ 60 วิ ฟอร์มยักษ์ (ไร้ต้น)",
                "🎬 ละครธรรมะซีนีมาติก 35mm (ไร้ต้น)",
                "🌌 ศิลปะธรรมะเหนือจริง (กรอบดำ)",
            ],
        )
        # Duplicate modes removed from Mode 10
        for removed in ("SHADIAN_ASSET_DIRECTOR", "TON_FREESTYLE_TALK", "WALK_TON_FRIEND", "COMIC_TON_FRIEND"):
            self.assertNotIn(removed, wf10_txt)


if __name__ == "__main__":
    unittest.main()
