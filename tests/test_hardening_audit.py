# -*- coding: utf-8 -*-
"""Unit tests for root-cause hardening audit (100% mocked, zero live calls)."""
from __future__ import annotations

import glob
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import auto_thumbnail_engine as ate  # noqa: E402
import dharma_pure_60s_engine as pure_eng  # noqa: E402
import fetch_free_media_assets as fma  # noqa: E402
import gemini_client  # noqa: E402
import nano_banana_hybrid as nbh  # noqa: E402
import production_delivery as pd  # noqa: E402
import public_api_context as pac  # noqa: E402
import shared_media_core as smc  # noqa: E402
import system_health_check as shc  # noqa: E402
import tripitaka_84000_engine as trip  # noqa: E402
import tripitaka_audiobook_engine as ab  # noqa: E402


def _http_err(code: int, url: str = "https://example.test/") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url=url, code=code, msg=f"HTTP {code}", hdrs=None, fp=io.BytesIO(b""))


class _FakeResp:
    def __init__(self, body: bytes, status: int = 200):
        self._buf = io.BytesIO(body)
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def getcode(self) -> int:
        return self.status

    def __enter__(self) -> "_FakeResp":
        return self

    def __exit__(self, *_a) -> bool:
        return False


def _mock_requests_resp(status: int, json_data=None, text: str = "") -> mock.Mock:
    r = mock.Mock()
    r.status_code = status
    r.text = text
    r.json.return_value = json_data if json_data is not None else {}
    return r


class TestSuttaCentralThreeTierHardening(unittest.TestCase):
    def test_tier1_sends_user_agent_and_retries_503_429(self) -> None:
        thai_html = "<article><h1>มูลปริยายสูตร</h1><p>" + ("ข้าพเจ้าได้สดับมาอย่างนี้ " * 12) + "</p></article>"
        seen_ua = []
        seq = {
            "suttaplex": [
                _mock_requests_resp(503),
                _mock_requests_resp(
                    200,
                    json_data=[
                        {
                            "original_title": "Mūlapariyāyasutta",
                            "volpages": "PTS MN 1.1",
                            "translations": [{"lang": "th", "author_uid": "siam_rath", "author": "Siam Rath", "segmented": False}],
                        }
                    ],
                ),
            ],
            "suttas": [
                _mock_requests_resp(429),
                _mock_requests_resp(200, json_data={"translation": {"title": "มูลปริยายสูตร", "text": thai_html}}),
            ],
        }

        def fake_get(url, headers=None, timeout=None):
            seen_ua.append((headers or {}).get("User-Agent", ""))
            if "/api/suttaplex/mn1" in url:
                return seq["suttaplex"].pop(0)
            if "/api/suttas/mn1/siam_rath" in url:
                return seq["suttas"].pop(0)
            return _mock_requests_resp(404)

        with mock.patch.object(trip.requests, "get", side_effect=fake_get), mock.patch.object(trip.time, "sleep") as m_sleep:
            res = trip._fetch_sutta_from_suttacentral("mn1")

        self.assertEqual(res["uid"], "mn1")
        self.assertEqual(res["lang"], "th")
        self.assertEqual(res["thai_title"], "มูลปริยายสูตร")
        self.assertTrue(all("AnimeStudioFactory/" in ua for ua in seen_ua))
        self.assertEqual(m_sleep.call_count, 2)

    def test_tier2_fallback_when_no_thai_translation_and_bilara_github(self) -> None:
        en_text = "So I have heard. At one time, when he was first awakened, the Buddha was staying in Uruvela on the bank of the Neranjara River. " * 2

        # 2A: suttaplex returns th=[] (like real ud1.1) -> falls back to API English bilarasuttas
        def fake_api_en(url, headers=None, timeout=None):
            if "/api/suttaplex/ud1.1" in url:
                return _mock_requests_resp(
                    200,
                    json_data=[
                        {
                            "original_title": "Paṭhamabodhisutta",
                            "volpages": "PTS Ud 1",
                            "translations": [
                                {"lang": "en", "author_uid": "sujato", "author": "Bhikkhu Sujato", "title": "Upon Awakening (1st)", "segmented": True},
                                {"lang": "pli", "author_uid": "ms", "segmented": True},
                            ],
                        }
                    ],
                )
            if "/api/bilarasuttas/ud1.1/sujato?lang=en" in url:
                return _mock_requests_resp(
                    200,
                    json_data={"keys_order": ["ud1.1:1.1", "ud1.1:1.2"], "translation_text": {"ud1.1:1.1": en_text, "ud1.1:1.2": ""}},
                )
            return _mock_requests_resp(404)

        with mock.patch.object(trip.requests, "get", side_effect=fake_api_en), mock.patch.object(trip.time, "sleep"):
            res = trip._fetch_sutta_from_suttacentral("ud1.1")
        self.assertEqual(res["uid"], "ud1.1")
        self.assertEqual(res["lang"], "en")
        self.assertIn("SuttaCentralFallback(en:sujato)", res["source_layer"])
        self.assertIn("Uruvela", res["body_text"])

        # 2B: SuttaCentral API completely 503 -> falls back to GitHub raw bilara-data English JSON
        def fake_gh_bilara(url, headers=None, timeout=None):
            if "bilara-data/published/translation/en/sujato/sutta/kn/ud/vagga1/ud1.1_translation-en-sujato.json" in url:
                return _mock_requests_resp(200, json_data={"ud1.1:1.1": en_text})
            return _mock_requests_resp(503 if "suttacentral.net" in url else 404)

        with mock.patch.object(trip.requests, "get", side_effect=fake_gh_bilara), mock.patch.object(trip.time, "sleep"):
            res2 = trip._fetch_sutta_from_suttacentral("ud1.1")
        self.assertEqual(res2["lang"], "en")
        self.assertIn("BilaraGitHubFallback(en:sujato)", res2["source_layer"])

    def test_tier3_local_seed_cache_does_not_overwrite_library_dir(self) -> None:
        self.assertTrue((trip.SEED_CACHE_DIR / "mn1.json").is_file())
        self.assertTrue((trip.SEED_CACHE_DIR / "ud1.1.json").is_file())

        with tempfile.TemporaryDirectory() as td:
            fake_lib = Path(td) / "lib"
            with (
                mock.patch.object(trip, "LIBRARY_DIR", fake_lib),
                mock.patch.object(trip.requests, "get", side_effect=requests.ConnectionError("offline")),
                mock.patch.object(trip.time, "sleep"),
            ):
                mn1 = trip.fetch_sutta_cached("mn1")
                ud1 = trip.fetch_sutta_cached("ud1.1")

            self.assertEqual(mn1["source_layer"], "LocalSeedCache")
            self.assertEqual(mn1["lang"], "th")
            self.assertGreater(trip._count_thai(mn1["body_text"]), 1000)
            self.assertEqual(ud1["source_layer"], "LocalSeedCache")
            self.assertEqual(ud1["lang"], "en")
            self.assertGreater(len(ud1["body_text"]), 500)
            # Must not pollute live cache directory with seed fallback
            self.assertFalse((fake_lib / "sc_mn" / "mn1.json").exists())
            self.assertFalse((fake_lib / "sc_ud" / "ud1.1.json").exists())

    def test_grounded_storytelling_handles_english_tier2_source(self) -> None:
        captured_prompt = {}
        sample_th = "ครั้งหนึ่งพระผู้มีพระภาคประทับอยู่ ณ เมืองอุรุเวลา ริมฝั่งแม่น้ำเนรัญชรา ใต้ต้นโพธิ์ " * 6

        def fake_rot(prompt, **kwargs):
            captured_prompt["text"] = prompt
            ok_v, val, _ = kwargs["validator"](sample_th)
            self.assertTrue(ok_v)
            return "", {"ok": True, "value": val, "model": "mock-gem"}

        with (
            mock.patch.object(pure_eng, "_get_gemini_keys", return_value=["AIzaTestKey"]),
            mock.patch.object(gemini_client, "generate_content_with_rotation", side_effect=fake_rot),
        ):
            story, ok = ab._build_grounded_sutta_storytelling(
                "So I have heard. At one time the Buddha stayed at Uruvela on the bank of the Neranjara river.",
                "ud1.1",
                "Upon Awakening (1st)",
                "Paṭhamabodhisutta",
                "",
                pure_eng,
            )
        self.assertTrue(ok)
        self.assertIn("อังกฤษ/บาลี", captured_prompt["text"])
        self.assertIn("ห้ามทิ้งประโยคภาษาอังกฤษ", captured_prompt["text"])
        self.assertIn("อุรุเวลา", story)


class TestPaidImageSecretAndWorkflowWiring(unittest.TestCase):
    def test_paid_image_key_precedence_across_all_scripts(self) -> None:
        both_off = {"GEMINI_IMAGE_PAID_KEY": "primary_k", "PAID_IMAGE_API_KEY": "legacy_k"}
        both = {"USE_PAID_IMAGE": "true", "GEMINI_IMAGE_PAID_KEY": "primary_k", "PAID_IMAGE_API_KEY": "legacy_k"}
        fallback_only = {"USE_PAID_IMAGE": "true", "GEMINI_IMAGE_PAID_KEY": "", "PAID_IMAGE_API_KEY": "legacy_k"}
        empty = {"USE_PAID_IMAGE": "true", "GEMINI_IMAGE_PAID_KEY": " ", "PAID_IMAGE_API_KEY": ""}

        # Default OFF (USE_PAID_IMAGE unset or false) must return empty string across image engines
        self.assertEqual(ate.resolve_paid_image_api_key(env=both_off), "")
        self.assertEqual(pd.resolve_paid_image_api_key(env=both_off), "")
        with mock.patch.dict(os.environ, both_off, clear=True):
            self.assertEqual(nbh.get_paid_image_key(), "")
            self.assertFalse(nbh.is_hybrid_enabled())

        # Opt-in ON (USE_PAID_IMAGE=true) preserves primary -> legacy precedence
        self.assertEqual(ate.resolve_paid_image_api_key(env=both), "primary_k")
        self.assertEqual(ate.resolve_paid_image_api_key(env=fallback_only), "legacy_k")
        self.assertEqual(ate.resolve_paid_image_api_key(env=empty), "")

        self.assertEqual(pd.resolve_paid_image_api_key(env=both), "primary_k")
        self.assertEqual(pd.resolve_paid_image_api_key(env=fallback_only), "legacy_k")
        self.assertEqual(pd.resolve_paid_image_api_key(env=empty), "")

        self.assertEqual(shc.resolve_paid_image_api_key(both_off), "primary_k")
        self.assertEqual(shc.check_secrets(fallback_only)["secrets"]["GEMINI_IMAGE_PAID_KEY"], "SET")
        self.assertEqual(shc.check_secrets(empty)["secrets"]["GEMINI_IMAGE_PAID_KEY"], "MISSING")

        with mock.patch.dict(os.environ, both, clear=True):
            self.assertEqual(nbh.get_paid_image_key(), "primary_k")
        with mock.patch.dict(os.environ, fallback_only, clear=True):
            self.assertEqual(nbh.get_paid_image_key(), "legacy_k")

    def test_generate_paid_cover_image_sends_ua_and_retries_429_503(self) -> None:
        seen_headers = []
        seq = [
            _mock_requests_resp(429, text="rate limit"),
            _mock_requests_resp(503, text="busy"),
            _mock_requests_resp(200, json_data={"candidates": []}),
        ]

        def fake_post(url, headers=None, json=None, timeout=None):
            seen_headers.append(headers or {})
            return seq.pop(0) if seq else _mock_requests_resp(200, json_data={"candidates": []})

        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch.dict(os.environ, {"USE_PAID_IMAGE": "true"}, clear=False),
            mock.patch.object(ate.requests, "post", side_effect=fake_post),
            mock.patch.object(ate.time, "sleep") as m_sleep,
        ):
            ok = ate.generate_paid_cover_image("serene ancient temple", Path(td) / "out.jpg", api_key="pk_1")

        self.assertFalse(ok)
        self.assertGreaterEqual(len(seen_headers), 3)
        self.assertTrue(all("AnimeStudioFactory/" in h.get("User-Agent", "") for h in seen_headers))
        self.assertGreaterEqual(m_sleep.call_count, 2)

    def test_target_workflows_wire_gemini_image_paid_key(self) -> None:
        required_wfs = (
            "96_system_health_check.yml",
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
            "auto_compilation.yml",
            "95_line_patch.yml",
        )
        for fname in required_wfs:
            txt = (ROOT / ".github" / "workflows" / fname).read_text(encoding="utf-8")
            self.assertIn("GEMINI_IMAGE_PAID_KEY: ${{ secrets.GEMINI_IMAGE_PAID_KEY }}", txt, fname)
            self.assertIn("PAID_IMAGE_API_KEY: ${{ secrets.PAID_IMAGE_API_KEY }}", txt, fname)

        # Ensure all 3 jobs in Mode 08 pass paid key
        wf08 = yaml.safe_load((ROOT / ".github" / "workflows" / "arcade_asmr_factory.yml").read_text(encoding="utf-8"))
        for job_name, job_cfg in wf08["jobs"].items():
            self.assertIn("GEMINI_IMAGE_PAID_KEY", job_cfg.get("env", {}), job_name)


class TestExternalApisEdgeTtsAndAllWorkflows(unittest.TestCase):
    def test_public_api_context_retries_503_for_wiki_and_met(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cache_p = Path(td) / "cache.json"
            calls = {"wiki": 0, "met": 0}

            def fake_open(req, timeout=None):
                u = req.full_url
                if "wikipedia.org/api/rest_v1/page/summary/" in u:
                    calls["wiki"] += 1
                    if calls["wiki"] == 1:
                        raise _http_err(503, u)
                    return _FakeResp(json.dumps({"title": "Buddhism", "extract": "Ancient tradition."}).encode("utf-8"))
                if "metmuseum.org/public/collection/v1.1/search" in u:
                    calls["met"] += 1
                    if calls["met"] == 1:
                        raise _http_err(503, u)
                    return _FakeResp(json.dumps({"objectIDs": []}).encode("utf-8"))
                raise _http_err(404, u)

            with (
                mock.patch.object(pac, "CACHE_PATH", cache_p),
                mock.patch("urllib.request.urlopen", side_effect=fake_open),
                mock.patch.object(pac.time, "sleep") as m_sleep,
            ):
                s = pac.fetch_wikipedia_summary("Buddhism")
                a = pac.fetch_met_public_domain_art("lotus", limit=2)

            self.assertEqual(s["title"], "Buddhism")
            self.assertEqual(a, [])
            self.assertEqual(calls["wiki"], 2)
            self.assertEqual(calls["met"], 2)
            self.assertEqual(m_sleep.call_count, 2)

    def test_fetch_free_media_retries_429_503_and_skips_retry_on_403_404(self) -> None:
        calls = {"n": 0}

        def fake_transient(req, timeout=None):
            calls["n"] += 1
            if calls["n"] < 3:
                raise _http_err(429 if calls["n"] == 1 else 503, req.full_url)
            return _FakeResp(json.dumps({"hits": []}).encode("utf-8"))

        with mock.patch("urllib.request.urlopen", side_effect=fake_transient), mock.patch.object(fma.time, "sleep") as m_sleep:
            data, status, err = fma._http_get_json("https://pixabay.com/api/?q=test")
        self.assertEqual(calls["n"], 3)
        self.assertEqual(status, 200)
        self.assertIsNone(err)
        self.assertEqual(data, {"hits": []})
        self.assertEqual(m_sleep.call_count, 2)

        for code in (403, 404):
            with (
                self.subTest(non_retry=code),
                mock.patch("urllib.request.urlopen", side_effect=_http_err(code)) as m_open,
                mock.patch.object(fma.time, "sleep") as m_sleep,
            ):
                data2, status2, _ = fma._http_get_json("https://freesound.org/apiv2/search/")
            self.assertIsNone(data2)
            self.assertEqual(status2, code)
            self.assertEqual(m_open.call_count, 1)
            m_sleep.assert_not_called()

    def test_synthesize_edge_tts_safe_retries_switches_voice_and_falls_back(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_p = Path(td) / "s01.mp3"
            seen_cmds = []

            def fake_run_fail(_cmd, **_kw):
                seen_cmds.append(list(_cmd))
                return mock.Mock(returncode=1)

            fake_gtts_cls = mock.MagicMock()
            fake_gtts_cls.return_value.save.side_effect = lambda p: Path(p).write_bytes(b"ID3" + b"\x00" * 1200)

            with (
                mock.patch.object(smc.time, "sleep"),
                mock.patch.dict(sys.modules, {"gtts": mock.Mock(gTTS=fake_gtts_cls)}),
            ):
                ok = smc.synthesize_edge_tts_safe(
                    "ทดสอบเสียง",
                    out_p,
                    voice="th-TH-NiwatNeural",
                    rate="+0%",
                    pitch="-2Hz",
                    max_attempts=3,
                    run_fn=fake_run_fail,
                )

            self.assertTrue(ok)
            self.assertEqual(len(seen_cmds), 3)
            # Final attempt should switch voice and drop --pitch
            self.assertIn("th-TH-PremwadeeNeural", seen_cmds[-1])
            self.assertFalse(any(str(a).startswith("--pitch=") for a in seen_cmds[-1]))
            fake_gtts_cls.assert_called_once()
            self.assertGreater(out_p.stat().st_size, 500)

    def test_all_18_workflows_valid_concurrency_timeout_and_git_rebase(self) -> None:
        wf_paths = sorted(glob.glob(str(ROOT / ".github" / "workflows" / "*.yml")))
        self.assertGreaterEqual(len(wf_paths), 18)

        for wf_path in wf_paths:
            name = Path(wf_path).name
            raw = Path(wf_path).read_text(encoding="utf-8")
            doc = yaml.safe_load(raw)
            self.assertIsInstance(doc, dict, name)

            # Concurrency group required on all workflows
            conc = doc.get("concurrency")
            self.assertIsInstance(conc, dict, f"{name} missing concurrency")
            self.assertIn("group", conc, f"{name} missing concurrency.group")
            self.assertIn("cancel-in-progress", conc, f"{name} missing concurrency.cancel-in-progress")

            # timeout-minutes required on every job
            jobs = doc.get("jobs") or {}
            self.assertTrue(jobs, f"{name} has no jobs")
            for job_id, job_cfg in jobs.items():
                self.assertIn("timeout-minutes", job_cfg, f"{name}:{job_id} missing timeout-minutes")
                for step in job_cfg.get("steps") or []:
                    run_cmd = str(step.get("run") or "")
                    if "git push" in run_cmd:
                        self.assertTrue(
                            ("git pull --rebase" in run_cmd) or ("safe_git_push.sh" in run_cmd),
                            f"{name}:{job_id} step '{step.get('name')}' runs git push without git pull --rebase",
                        )


if __name__ == "__main__":
    unittest.main()
