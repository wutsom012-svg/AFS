# -*- coding: utf-8 -*-
"""Unit tests for scripts/youtube_draft_uploader.py and workflow 94 (100% mocked)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import auto_seo_pack as asp  # noqa: E402
import youtube_draft_uploader as ydu  # noqa: E402


class TestYouTubeDraftUploader(unittest.TestCase):
    def _create_episode_files(self, td: Path, episode: str = "EP01") -> tuple[Path, Path, Path]:
        seo = asp.generate_seo_pack(
            episode,
            "ความลับแห่งสติในชีวิตประจำวัน",
            td,
            mode="02",
            keys=[],
        )
        video_p = td / f"{episode}.mp4"
        video_p.write_bytes(b"FAKE-MP4-BINARY-PAYLOAD")
        thumb_p = td / f"{episode}_thumb.jpg"
        thumb_p.write_bytes(b"\xff\xd8\xff\xe0FAKEJPEG")
        return video_p, Path(seo["meta_path"]), thumb_p

    def test_privacy_lock_and_metadata_loading(self) -> None:
        self.assertEqual(ydu.validate_privacy_status("private"), "private")
        self.assertEqual(ydu.validate_privacy_status("UNLISTED"), "unlisted")
        for bad in ("public", "PUBLIC", "", "draft", "everyone"):
            with self.assertRaises(ValueError):
                ydu.validate_privacy_status(bad)

        with tempfile.TemporaryDirectory() as td:
            video_p, meta_p, thumb_p = self._create_episode_files(Path(td), "EP07")
            meta = ydu.load_youtube_metadata(meta_p, title_index=1, mode="02")
            self.assertTrue(1 <= len(meta["title"]) <= ydu.MAX_TITLE_LEN)
            self.assertTrue(meta["description"])
            self.assertTrue(all(not t.startswith("#") for t in meta["tags"]))
            self.assertLessEqual(len(",".join(meta["tags"])), ydu.MAX_TAGS_TOTAL_CHARS)
            self.assertEqual(meta["category_id"], "27")

            found_thumb = ydu.find_companion_thumbnail(meta_p, video_p)
            self.assertEqual(found_thumb, thumb_p)

            payload = ydu.build_upload_payload(meta)
            self.assertEqual(payload["status"]["privacyStatus"], "private")
            self.assertFalse(payload["status"]["selfDeclaredMadeForKids"])

    def test_dry_run_and_graceful_skips_make_zero_network_calls(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video_p, meta_p, thumb_p = self._create_episode_files(Path(td), "EP02")
            with (
                mock.patch("youtube_draft_uploader.requests.post") as m_post,
                mock.patch("youtube_draft_uploader.requests.put") as m_put,
            ):
                res_dry = ydu.upload_draft_video(
                    video_p,
                    meta_p,
                    mode="02",
                    dry_run=True,
                    env={},
                )
                self.assertEqual(res_dry["status"], "dry_run")
                self.assertTrue(res_dry["dry_run"])
                self.assertFalse(res_dry["uploaded"])
                self.assertEqual(res_dry["privacy_status"], "private")
                self.assertEqual(res_dry["thumbnail_path"], str(thumb_p))

                res_disabled = ydu.upload_draft_video(
                    video_p,
                    meta_p,
                    mode="02",
                    respect_enable_flag=True,
                    env={"ENABLE_AUTO_UPLOAD": "false"},
                )
                self.assertEqual(res_disabled["status"], "skipped")
                self.assertEqual(res_disabled["reason"], "auto_upload_disabled")

                res_missing = ydu.upload_draft_video(
                    video_p,
                    meta_p,
                    mode="02",
                    respect_enable_flag=True,
                    env={"ENABLE_AUTO_UPLOAD": "true"},
                )
                self.assertEqual(res_missing["status"], "skipped")
                self.assertEqual(res_missing["reason"], "missing_youtube_secrets")
                self.assertEqual(
                    res_missing["missing_env"],
                    ["YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN_02"],
                )

                m_post.assert_not_called()
                m_put.assert_not_called()

    def test_full_mocked_oauth_resumable_upload_and_thumbnail_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video_p, meta_p, thumb_p = self._create_episode_files(Path(td), "HIST01")
            env = {
                "ENABLE_AUTO_UPLOAD": "true",
                "YOUTUBE_CLIENT_ID": "cid_secret_123",
                "YOUTUBE_CLIENT_SECRET": "csec_secret_456",
                "YOUTUBE_REFRESH_TOKEN_03": "rtok_secret_789",
            }
            tok_resp = mock.MagicMock(status_code=200, text="{}")
            tok_resp.json.return_value = {"access_token": "acc_tok_abc"}

            init_resp = mock.MagicMock(status_code=200, text="", headers={"Location": "https://upload.example/session/1"})
            put_resp = mock.MagicMock(status_code=200, text="{}")
            put_resp.json.return_value = {"id": "yt_vid_999"}
            thumb_ok = mock.MagicMock(status_code=200, text="{}")

            with (
                mock.patch("youtube_draft_uploader.requests.post", side_effect=[tok_resp, init_resp, thumb_ok]) as m_post,
                mock.patch("youtube_draft_uploader.requests.put", return_value=put_resp) as m_put,
            ):
                res = ydu.upload_draft_video(
                    video_p,
                    meta_p,
                    mode="03",
                    privacy_status="unlisted",
                    respect_enable_flag=True,
                    env=env,
                )

            self.assertEqual(res["status"], "uploaded")
            self.assertTrue(res["uploaded"])
            self.assertEqual(res["video_id"], "yt_vid_999")
            self.assertEqual(res["video_url"], "https://www.youtube.com/watch?v=yt_vid_999")
            self.assertTrue(res["thumbnail_uploaded"])
            self.assertEqual(m_post.call_count, 3)
            self.assertEqual(m_post.call_args_list[0].args[0], ydu.OAUTH_TOKEN_URL)
            self.assertEqual(m_post.call_args_list[1].args[0], ydu.YT_VIDEO_UPLOAD_URL)
            self.assertEqual(m_post.call_args_list[1].kwargs["json"]["status"]["privacyStatus"], "unlisted")
            self.assertEqual(m_post.call_args_list[2].args[0], ydu.YT_THUMBNAIL_UPLOAD_URL)
            self.assertEqual(m_post.call_args_list[2].kwargs["params"]["videoId"], "yt_vid_999")
            m_put.assert_called_once()
            self.assertEqual(m_put.call_args.args[0], "https://upload.example/session/1")

            # Thumbnail failure should not abort successful video upload
            thumb_err = mock.MagicMock(status_code=403, text="forbidden acc_tok_abc")
            with (
                mock.patch("youtube_draft_uploader.requests.post", side_effect=[tok_resp, init_resp, thumb_err]),
                mock.patch("youtube_draft_uploader.requests.put", return_value=put_resp),
            ):
                res_th_fail = ydu.upload_draft_video(video_p, meta_p, mode="03", env=env)
            self.assertTrue(res_th_fail["uploaded"])
            self.assertFalse(res_th_fail["thumbnail_uploaded"])
            self.assertNotIn("acc_tok_abc", res_th_fail["thumbnail_error"])
            self.assertIn("***", res_th_fail["thumbnail_error"])

    def test_workflow_94_yaml_contract(self) -> None:
        wf94_path = ROOT / ".github" / "workflows" / "94_youtube_draft_upload.yml"
        self.assertTrue(wf94_path.is_file())
        raw = wf94_path.read_text(encoding="utf-8")
        doc = yaml.safe_load(raw)
        self.assertEqual(doc["name"], "94 🚀 อัปโหลดร่าง YouTube (Private Draft)")
        inputs = doc[True]["workflow_dispatch"]["inputs"]
        self.assertEqual(inputs["privacy_status"]["default"], "private")
        self.assertEqual(inputs["privacy_status"]["options"], ["private", "unlisted"])
        self.assertTrue(inputs["dry_run"]["default"])
        self.assertIn("vars.ENABLE_AUTO_UPLOAD == 'true'", raw)
        self.assertIn("secrets.YOUTUBE_CLIENT_ID", raw)
        self.assertIn("secrets.YOUTUBE_CLIENT_SECRET", raw)


if __name__ == "__main__":
    unittest.main()
