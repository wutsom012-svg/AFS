# -*- coding: utf-8 -*-
"""Unit tests for scripts/system_health_check.py and workflow 96 (100% mocked)."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import system_health_check as shc  # noqa: E402


def _mock_proc(returncode: int = 0, stdout: str = "", stderr: str = ""):
    p = mock.MagicMock()
    p.returncode = returncode
    p.stdout = stdout
    p.stderr = stderr
    return p


class TestSystemHealthCheck(unittest.TestCase):
    def _build_fake_repo(self, root: Path) -> Path:
        (root / "_fonts").mkdir(parents=True)
        (root / "_fonts" / "Kanit-Bold.ttf").write_bytes(b"FONT")

        bgm_dharma = root / "assets" / "bgm" / "dharma"
        bgm_anime = root / "assets" / "bgm" / "anime"
        bgm_dharma.mkdir(parents=True)
        bgm_anime.mkdir(parents=True)
        (bgm_dharma / "calm.mp3").write_bytes(b"\x00" * 5000)
        (bgm_dharma / "peace.mp3").write_bytes(b"\x00" * 5000)
        (bgm_anime / "battle.mp3").write_bytes(b"\x00" * 5000)
        (bgm_anime / ".gitkeep").write_bytes(b"")
        (bgm_anime / "tiny.mp3").write_bytes(b"x" * 100)  # below min_bytes

        for m in ("01", "02", "03", "09", "92"):
            d = root / "assets" / "covers" / m
            d.mkdir(parents=True)
            (d / ".gitkeep").write_bytes(b"")
        (root / "assets" / "covers" / "01" / "EP01.png").write_bytes(b"PNG")
        (root / "assets" / "covers" / "01" / "logo.png").write_bytes(b"LOGO")
        (root / "assets" / "covers" / "03" / "default_cover.jpg").write_bytes(b"DEF")

        (root / "config").mkdir(parents=True)
        (root / "config" / "thai_pronunciation.json").write_text(
            json.dumps({"_comment": "ignored", "พุทธกาล": "พุด-ทะ-กาน", "ทว่า": "ทะว่า"}, ensure_ascii=False),
            encoding="utf-8",
        )

        ep_dir = root / "episodes"
        ep_dir.mkdir(parents=True)
        (ep_dir / "tripitaka_book_cursor.json").write_text(
            json.dumps({"active_book": "book1.docx", "books": {"book1.docx": {}}}, ensure_ascii=False),
            encoding="utf-8",
        )
        (ep_dir / "tipitaka_84000_cursor.json").write_text(
            json.dumps({"episode_no": 4, "next_uid": "mn4", "last_episode_id": "mn3"}, ensure_ascii=False),
            encoding="utf-8",
        )
        (ep_dir / "history_topics_cursor.json").write_text(
            json.dumps({"episode_no": 2, "index": 1, "topics": [{}, {}, {}], "last_episode_id": "HIST-01"}),
            encoding="utf-8",
        )
        (ep_dir / "english_dialogue_cursor.json").write_text("{corrupt json", encoding="utf-8")
        (ep_dir / "compilation_history.json").write_text(
            json.dumps({"compiled": {"a.mp4": {}, "b.mp4": {}}}),
            encoding="utf-8",
        )
        return root

    def test_check_secrets_never_leaks_values_and_checks_all_9_keys(self) -> None:
        sentinels = {
            "GEMINI_API_KEYS": "SUPER_SECRET_GEMINI_KEY_VALUE_12345",
            "TELEGRAM_BOT_TOKEN": "999888777:AAHSECRET_TOKEN_XYZ",
            "TELEGRAM_CHAT_ID": "-100999888777",
            "DHARMA_GAS_URL": "https://script.google.com/macros/s/SECRET_GAS_ID/exec",
            "PAID_IMAGE_API_KEY": "PAID_KEY_SECRET_ABC",
            "PIXABAY_API_KEY": "",
            "FREESOUND_API_KEY": "   ",
            "ELEVENLABS_API_KEY": "EL_SECRET_999",
        }
        res = shc.check_secrets(sentinels)
        self.assertEqual(set(res["secrets"].keys()), set(shc.ALL_CHECKED_SECRETS))
        self.assertEqual(len(res["secrets"]), 9)
        self.assertTrue(res["core_ready"])
        self.assertEqual(res["secrets"]["GEMINI_API_KEYS"], "SET")
        self.assertEqual(res["secrets"]["GEMINI_IMAGE_PAID_KEY"], "SET")
        self.assertEqual(res["secrets"]["PIXABAY_API_KEY"], "MISSING")
        self.assertEqual(res["secrets"]["FREESOUND_API_KEY"], "MISSING")
        self.assertEqual(res["secrets"]["YOUTUBE_CLIENT_ID"], "MISSING")
        self.assertEqual(res["missing_optional"], ["PIXABAY_API_KEY", "FREESOUND_API_KEY", "YOUTUBE_CLIENT_ID"])

        res_primary = shc.check_secrets({"GEMINI_IMAGE_PAID_KEY": "PRIMARY_PAID_SECRET_XYZ"})
        self.assertEqual(res_primary["secrets"]["GEMINI_IMAGE_PAID_KEY"], "SET")
        res_empty = shc.check_secrets({"GEMINI_IMAGE_PAID_KEY": "  ", "PAID_IMAGE_API_KEY": ""})
        self.assertEqual(res_empty["secrets"]["GEMINI_IMAGE_PAID_KEY"], "MISSING")

        dumped = json.dumps(res, ensure_ascii=False)
        for val in sentinels.values():
            clean = val.strip()
            if clean:
                self.assertNotIn(clean, dumped)

        with tempfile.TemporaryDirectory() as td:
            repo = self._build_fake_repo(Path(td))
            with (
                mock.patch("system_health_check.subprocess.run", return_value=_mock_proc(0, "/usr/share/fonts/Loma.ttf\n")),
                mock.patch("system_health_check.ImageFont.truetype", return_value=mock.MagicMock()),
            ):
                report = shc.run_health_check(repo_root=repo, env=sentinels)
            text = shc.format_health_report_th(report)
            self.assertIn("พร้อมใช้", text)
            self.assertIn("ตัวเสริมที่ยังไม่ได้ใส่", text)
            self.assertNotIn("??", text)
            self.assertNotIn("!!", text)
            for val in sentinels.values():
                clean = val.strip()
                if clean:
                    self.assertNotIn(clean, text)
                    self.assertNotIn(clean, json.dumps(report, ensure_ascii=False))

    def test_resource_checks_and_corrupt_cursor_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = self._build_fake_repo(Path(td))
            with (
                mock.patch("system_health_check.subprocess.run", return_value=_mock_proc(0, "/usr/share/fonts/Loma.ttf\n/usr/share/fonts/Garuda.ttf\n")),
                mock.patch("system_health_check.ImageFont.truetype", return_value=mock.MagicMock()),
            ):
                fonts = shc.check_thai_fonts(repo)
            self.assertTrue(fonts["pillow_ok"])
            self.assertTrue(fonts["ffmpeg_ok"])
            self.assertEqual(fonts["ffmpeg_fonts_count"], 2)

            bgm = shc.check_bgm_pool(repo)
            self.assertEqual(bgm["total"], 3)
            self.assertEqual(bgm["by_category"], {"anime": 1, "dharma": 2})
            self.assertTrue(bgm["zero_drone_ready"])

            covers = shc.check_covers(repo)
            self.assertEqual(covers["total_covers"], 1)
            self.assertTrue(covers["modes"]["01"]["has_logo"])
            self.assertTrue(covers["modes"]["03"]["has_default_cover"])
            self.assertEqual(covers["modes"]["02"]["cover_count"], 0)
            self.assertEqual(covers["logos_present"], ["01"])

            pdict = shc.check_pronunciation_dict(repo)
            self.assertTrue(pdict["valid_json"])
            self.assertEqual(pdict["entry_count"], 2)

            counters = shc.check_episode_counters(repo)
            self.assertEqual(counters["01"]["active_book"], "book1.docx")
            self.assertEqual(counters["02"]["episode_no"], 4)
            self.assertEqual(counters["03"]["total_topics"], 3)
            self.assertFalse(counters["04"]["valid_json"])
            self.assertEqual(counters["92"]["compiled_count"], 2)

    def test_send_telegram_and_cli_and_workflow_96(self) -> None:
        with mock.patch("system_health_check.requests.post") as m_post:
            self.assertFalse(shc.send_health_report_telegram("hi", bot_token="", chat_id=""))
            m_post.assert_not_called()

        ok_resp = mock.MagicMock(status_code=200, text="ok")
        with mock.patch("system_health_check.requests.post", return_value=ok_resp) as m_post:
            self.assertTrue(shc.send_health_report_telegram("รายงาน", bot_token="123:TOK", chat_id="456"))
            m_post.assert_called_once()
            self.assertIn("bot123:TOK/sendMessage", m_post.call_args.args[0])

        with mock.patch("system_health_check.requests.post", side_effect=RuntimeError("bad bot123:TOK")):
            self.assertFalse(shc.send_health_report_telegram("รายงาน", bot_token="123:TOK", chat_id="456"))

        with tempfile.TemporaryDirectory() as td:
            repo = self._build_fake_repo(Path(td))
            summary_file = Path(td) / "summary.md"
            buf = io.StringIO()
            with (
                mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary_file)}, clear=True),
                mock.patch("system_health_check.subprocess.run", return_value=_mock_proc(0, "/usr/share/fonts/Loma.ttf\n")),
                mock.patch("system_health_check.ImageFont.truetype", return_value=mock.MagicMock()),
                redirect_stdout(buf),
            ):
                rc = shc.main(["--repo-root", str(repo), "--no-telegram"])
            self.assertEqual(rc, 0)
            self.assertIn("รายงานตรวจสุขภาพระบบ", buf.getvalue())
            self.assertTrue(summary_file.is_file())

            with mock.patch.dict(os.environ, {}, clear=True), redirect_stdout(io.StringIO()):
                rc_strict = shc.main(["--repo-root", str(repo), "--no-telegram", "--strict"])
            self.assertEqual(rc_strict, 1)

        wf96_path = ROOT / ".github" / "workflows" / "96_system_health_check.yml"
        self.assertTrue(wf96_path.is_file())
        doc96 = yaml.safe_load(wf96_path.read_text(encoding="utf-8"))
        self.assertEqual(doc96["name"], "96 🩺 ตรวจสุขภาพระบบ & เช็กคีย์ (Preflight)")
        self.assertIn("workflow_dispatch", doc96[True])
        wf96_txt = wf96_path.read_text(encoding="utf-8")
        for key in shc.ALL_CHECKED_SECRETS:
            self.assertIn(f"secrets.{key}", wf96_txt)


if __name__ == "__main__":
    unittest.main()
