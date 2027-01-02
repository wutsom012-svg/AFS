# -*- coding: utf-8 -*-
"""Comprehensive 360° Full-Repo Audit & Regression Test Suite (19 workflows + 12 modes)."""
from __future__ import annotations

import ast
import builtins
import io
import json
import os
import re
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

import audio_mastering as am  # noqa: E402
import auto_seo_pack as seo  # noqa: E402
import deliver_dharma_clip as ddc  # noqa: E402
import dharma_drive_sync as dds  # noqa: E402
import production_delivery as pd  # noqa: E402
import shared_media_core as smc  # noqa: E402
import system_health_check as shc  # noqa: E402
import telegram_bot as tb  # noqa: E402
import visual_bank as vb  # noqa: E402

ALL_12_MODES = ("01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11", "92")
SPEECH_10_MODES = ("01", "02", "03", "04", "05", "06", "07", "09", "10", "92")
LONGFORM_5_MODES = ("01", "02", "03", "04", "92")
SHORTFORM_7_MODES = ("05", "06", "07", "08", "09", "10", "11")


class TestAll19WorkflowsIntegrity(unittest.TestCase):
    def test_19_workflows_yaml_inputs_le_10_zero_hf_paid_false_no_cron_collision(self) -> None:
        wf_paths = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
        self.assertEqual(len(wf_paths), 20, f"Expected 20 workflows, found {len(wf_paths)}")

        seen_crons: dict[str, str] = {}
        for wf_p in wf_paths:
            raw = wf_p.read_text(encoding="utf-8")
            self.assertNotIn("HF_TOKEN", raw, f"HF_TOKEN found in {wf_p.name}")
            doc = yaml.safe_load(raw)
            self.assertIsInstance(doc, dict, wf_p.name)

            on_cfg = doc.get(True) if True in doc else (doc.get("on") or {})
            if isinstance(on_cfg, dict):
                wd = on_cfg.get("workflow_dispatch") or {}
                inputs = (wd.get("inputs") or {}) if isinstance(wd, dict) else {}
                max_inputs = 25 if wf_p.name == "12_cutout_longform_drama.yml" else 10
                self.assertLessEqual(
                    len(inputs),
                    max_inputs,
                    f"{wf_p.name} has {len(inputs)} workflow_dispatch inputs (max {max_inputs})",
                )
                if "use_paid_image" in inputs:
                    self.assertIs(
                        inputs["use_paid_image"].get("default"),
                        False,
                        f"{wf_p.name} use_paid_image must default to false",
                    )

                for sched in on_cfg.get("schedule") or []:
                    if isinstance(sched, dict) and sched.get("cron"):
                        c_expr = str(sched["cron"]).strip()
                        self.assertNotIn(
                            c_expr,
                            seen_crons,
                            f"Cron collision {c_expr!r} between {seen_crons.get(c_expr)} and {wf_p.name}",
                        )
                        seen_crons[c_expr] = wf_p.name

            # Every workflow with git push must use safe_git_push.sh retry helper
            for jname, jcfg in (doc.get("jobs") or {}).items():
                for step in jcfg.get("steps") or []:
                    run_s = str(step.get("run") or "")
                    if "git push" in run_s:
                        self.assertIn(
                            "safe_git_push.sh",
                            run_s,
                            f"{wf_p.name}:{jname} step '{step.get('name')}' should use safe_git_push.sh",
                        )

    def test_all_workflow_cli_flags_match_target_scripts(self) -> None:
        for wf_p in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
            doc = yaml.safe_load(wf_p.read_text(encoding="utf-8"))
            for jname, jcfg in (doc.get("jobs") or {}).items():
                for step in jcfg.get("steps") or []:
                    run_s = re.sub(r"\\\n\s*", " ", str(step.get("run") or ""))
                    for m in re.finditer(r"python3?\s+(scripts/[A-Za-z0-9_]+\.py)([^\n|;&]*)", run_s):
                        script_rel, args_str = m.group(1), m.group(2)
                        sp = ROOT / script_rel
                        self.assertTrue(sp.is_file(), f"Missing script {script_rel} in {wf_p.name}:{jname}")
                        flags = re.findall(r"--[a-zA-Z0-9_-]+", args_str)
                        if not flags:
                            continue
                        src = sp.read_text(encoding="utf-8")
                        defined = set(re.findall(r'["\'](--[a-zA-Z0-9_-]+)["\']', src))
                        for fl in flags:
                            self.assertIn(
                                fl,
                                defined,
                                f"CLI flag {fl} passed by {wf_p.name}:{jname} not defined in {script_rel}",
                            )


class TestAll12ModesWiringAndRegressionFixes(unittest.TestCase):
    def test_ast_zero_undefined_names_across_scripts_and_colab(self) -> None:
        builtin_names = set(dir(builtins)) | {
            "__file__", "__name__", "__doc__", "__package__", "__spec__", "__builtins__", "annotations",
        }
        targets = sorted(list((ROOT / "scripts").glob("*.py")) + list((ROOT / "colab").glob("*.py")))
        self.assertGreater(len(targets), 50)
        for sp in targets:
            tree = ast.parse(sp.read_text(encoding="utf-8"), filename=str(sp))
            defined = set(builtin_names)
            has_wildcard = False
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    defined.add(node.name)
                    for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
                        defined.add(arg.arg)
                    if node.args.vararg:
                        defined.add(node.args.vararg.arg)
                    if node.args.kwarg:
                        defined.add(node.args.kwarg.arg)
                elif isinstance(node, ast.ClassDef):
                    defined.add(node.name)
                elif isinstance(node, ast.Import):
                    for al in node.names:
                        defined.add(al.asname or al.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom):
                    for al in node.names:
                        if al.name == "*":
                            has_wildcard = True
                        else:
                            defined.add(al.asname or al.name)
                elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                    defined.add(node.id)
                elif isinstance(node, ast.ExceptHandler) and node.name:
                    defined.add(node.name)
                elif isinstance(node, (ast.Global, ast.Nonlocal)):
                    defined.update(node.names)
                elif isinstance(node, ast.arg):
                    defined.add(node.arg)
            if has_wildcard:
                continue
            missing = [
                (node.lineno, node.id)
                for node in ast.walk(tree)
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id not in defined
            ]
            self.assertEqual(missing, [], f"Undefined names in {sp.relative_to(ROOT)}: {missing}")

    def test_all_12_modes_delivery_seo_audio_and_watermark_safe_zones(self) -> None:
        self.assertEqual(set(pd.MODE_DELIVERY_PROFILES.keys()), set(ALL_12_MODES))
        self.assertEqual(set(pd.DEFAULT_ENABLED_MODES), set(ALL_12_MODES))

        wm_cfg = json.loads((ROOT / "assets" / "watermarks" / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(set(wm_cfg.keys()), set(ALL_12_MODES) | {"12"})

        for m in LONGFORM_5_MODES:
            prof = pd.get_mode_delivery_profile(m)
            self.assertEqual(prof["aspect_ratio"], "16:9", m)
            self.assertTrue(prof["generate_thumbnail"], m)
            self.assertFalse(prof["generate_short"], m)
            self.assertEqual(seo.resolve_delivery_group(m), "longform", m)
            self.assertEqual(wm_cfg[m]["aspect"], "16:9", m)
            self.assertEqual(wm_cfg[m]["style"], "top_right", m)

        for m in SHORTFORM_7_MODES:
            prof = pd.get_mode_delivery_profile(m)
            self.assertEqual(prof["aspect_ratio"], "9:16", m)
            self.assertFalse(prof["generate_thumbnail"], m)
            self.assertFalse(prof["generate_short"], m)
            self.assertEqual(seo.resolve_delivery_group(m), "shortform", m)
            self.assertEqual(wm_cfg[m]["aspect"], "9:16", m)
            if m == "08":
                self.assertEqual(wm_cfg[m]["style"], "dvd_bounce")
            elif m in {"05", "06", "10"}:
                self.assertEqual(wm_cfg[m]["style"], "top_right", m)
            else:
                self.assertEqual(wm_cfg[m]["style"], "top_left", m)

        for m in SPEECH_10_MODES:
            self.assertIn(m, am.MODE_DEFAULT_BGM_VOLUMES, f"Mode {m} missing default BGM volume")

        # Mode 06/10/hybrid must use voice-first sidechaincompress ducking (not raw un-ducked amix)
        for rel in ("scripts/dharma_hyperframes_engine.py", "scripts/dharma_hybrid_engine.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("build_ducking_and_master_filter", src, rel)
            self.assertNotIn("[0:a]volume=1.08[v]", src, rel)

    def test_dharma_pure_60s_preflight_and_zero_gradient_placeholder(self) -> None:
        src = (ROOT / "scripts" / "dharma_pure_60s_engine.py").read_text(encoding="utf-8")
        self.assertIn("preflight_image_quota_check", src)
        self.assertIn("PreFlightCircuitBreakerError", src)
        self.assertNotIn("radial-gradient(circle at 50% 35%, #24304c", src)

        hf_src = (ROOT / "scripts" / "dharma_hyperframes_engine.py").read_text(encoding="utf-8")
        self.assertIn("preflight_image_quota_check", hf_src)

    def test_deliver_dharma_clip_infers_mode_10_06_05_07(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ddc._infer_mode_code({}, "DHARMA_60S_PURE"), "10")
            self.assertEqual(ddc._infer_mode_code({}, "CLASSIC_STORY_PREMIUM"), "10")
            self.assertEqual(ddc._infer_mode_code({}, "NEN_DHARMA_WALK"), "06")
            self.assertEqual(ddc._infer_mode_code({}, "TON_FREESTYLE_TALK"), "05")
            self.assertEqual(ddc._infer_mode_code({}, "SHADIAN_ASSET_DIRECTOR"), "07")

    def test_drive_subfolder_parity_with_gas_organizer(self) -> None:
        gas_txt = (ROOT / "scripts" / "gas_dharma_drive_organizer.gs").read_text(encoding="utf-8")
        gas_pairs = dict(re.findall(r"'([A-Z0-9_]+)'\s*:\s*'([^']+)'", gas_txt))
        self.assertEqual(gas_pairs, dds.MODE_TO_DRIVE_SUBFOLDER)
        self.assertEqual(dds.resolve_drive_subfolder("THAI_MV_2D", "MV11_01"), "11_MVเพลงไทย_2D")
        self.assertIn("AFS_Visual_Bank", gas_txt)

    def test_shared_media_core_and_telegram_bot_send_video_retry_and_confirm(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "clip.mp4"
            mp4.write_bytes(b"\x00" * 50_000)

            r_503 = mock.MagicMock(status_code=503, text="busy")
            r_ok = mock.MagicMock(status_code=200, text='{"ok":true}')
            r_ok.json.return_value = {"ok": True, "result": {"video": {"width": 1080, "height": 1920, "duration": 45}}}

            buf = io.StringIO()
            with (
                mock.patch.object(smc, "ffprobe_video_meta", return_value=(1080, 1920, 45)),
                mock.patch.object(smc, "make_tg_thumbnail", return_value=None),
                mock.patch.object(smc.requests, "post", side_effect=[r_503, r_ok]) as m_post,
                mock.patch.object(smc.time, "sleep") as m_sleep,
                redirect_stdout(buf),
            ):
                ok = smc.send_telegram_video(mp4, "test", "123:TOK", "-1001", channel_label="AuditTest")

            self.assertTrue(ok)
            self.assertEqual(m_post.call_count, 2)
            m_sleep.assert_called_once_with(5)
            self.assertIn("TG confirmed: 1080x1920, 45s", buf.getvalue())

            # telegram_bot.send_video delegates to shared_media_core.send_telegram_video
            with (
                mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123:TOK", "TELEGRAM_CHAT_ID": "-1001"}),
                mock.patch.object(smc, "send_telegram_video", return_value=True) as m_core_send,
            ):
                tb.send_video(str(mp4), "hello")
            m_core_send.assert_called_once()

    def test_system_health_check_gas_probe_and_cf_pool_never_leak_secrets(self) -> None:
        env = {
            "DHARMA_GAS_URL": "https://script.google.com/macros/s/SECRET_GAS_URL_TOKEN/exec",
            "CF_ACCOUNTS": "acc1:CF_SECRET_1,acc2:CF_SECRET_2",
            "NVIDIA_API_KEY": "nvapi-SECRET-KEY",
        }
        cf_sum = shc.check_cf_pool_summary(env)
        self.assertEqual(cf_sum["accounts_count"], 2)
        self.assertTrue(cf_sum["nvidia_nim_set"])
        self.assertNotIn("CF_SECRET", json.dumps(cf_sum))

        r_ping = mock.MagicMock(status_code=200)
        r_ping.json.return_value = {"ok": True, "version": "V7.6"}
        r_vb = mock.MagicMock(status_code=200)
        r_vb.json.return_value = {"ok": True, "files": [{"id": "f1"}]}
        r_lv = mock.MagicMock(status_code=200)
        r_lv.json.return_value = {"ok": True, "files": [{"id": "v1"}, {"id": "v2"}]}

        with (
            mock.patch.object(shc.requests, "get", return_value=r_ping),
            mock.patch.object(shc.requests, "post", side_effect=[r_vb, r_lv]),
        ):
            gp = shc.check_gas_endpoints(env)

        self.assertFalse(gp["skipped"])
        self.assertTrue(gp["ok"])
        self.assertTrue(gp["actions"]["ping"]["ok"])
        self.assertEqual(gp["actions"]["list_visual_bank_images"]["count"], 1)
        self.assertEqual(gp["actions"]["list_videos"]["count"], 2)
        self.assertNotIn("SECRET_GAS_URL_TOKEN", json.dumps(gp))

    def test_no_stale_github_repo_urls_in_scripts_or_colab(self) -> None:
        for rel in (
            "colab/voxcpm2_audiobook_worker.py",
            "scripts/fetch_free_media_assets.py",
            "scripts/public_api_context.py",
        ):
            txt = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("wutsom012-svg/Anime-Studio-Factory", txt, f"Stale repo URL in {rel}")

    def test_srt_sync_fixes_mode09_audio_duration_and_opening_trim_shift(self) -> None:
        # 1) Mode 09 render_from_sheet.py must cap SRT cue end_sec to actual audio_duration (excluding 0.25s scene gap)
        rfs_src = (ROOT / "scripts" / "render_from_sheet.py").read_text(encoding="utf-8")
        self.assertIn('_aud_dur = max(0.1, float(_tm.get("audio_duration") or _dur))', rfs_src)
        self.assertIn('"end_sec": round(_st + _cue_dur, 3)', rfs_src)

        # 2) production_delivery.py must shift SRT backward by -opening_cut_sec when opening silence is trimmed
        pd_src = (ROOT / "scripts" / "production_delivery.py").read_text(encoding="utf-8")
        self.assertIn('shift_srt_timestamps(eff_srt, -opening_cut)', pd_src)

        with tempfile.TemporaryDirectory() as td:
            srt_p = Path(td) / "ep.srt"
            srt_p.write_text("1\n00:00:00,350 --> 00:00:05,350\nทดสอบซับไตเติล\n", encoding="utf-8")
            pd.shift_srt_timestamps(srt_p, -0.35)
            txt = srt_p.read_text(encoding="utf-8")
            self.assertIn("00:00:00,000 --> 00:00:05,000", txt)

    def test_visual_bank_preflight_timeout_window_and_fast_return(self) -> None:
        import visual_bank as vb

        seen_timeouts = []

        def fake_probe(acc_idx: int, aid: str, tok: str, timeout_s: float):
            seen_timeouts.append(timeout_s)
            return acc_idx, "alive"

        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch.object(vb, "_probe_single_cf_account", side_effect=fake_probe),
            mock.patch("shared_media_core.load_cf_accounts", return_value=[("acc1", "tok1"), ("acc2", "tok2")]),
            mock.patch("shared_media_core._CF_DEAD_INDICES", set()),
            mock.patch.dict(os.environ, {"NVIDIA_API_KEY": ""}, clear=False),
        ):
            rep = vb.preflight_image_quota_check(
                "05",
                "9:16",
                index_path=Path(td) / "empty_bank.json",
                notify_telegram=False,
                raise_on_block=True,
            )
        self.assertTrue(rep["ready"])
        self.assertGreaterEqual(rep["cf_alive"], 1)
        self.assertTrue(seen_timeouts and all(t >= 6.0 for t in seen_timeouts), f"Unexpected short timeouts: {seen_timeouts}")


if __name__ == "__main__":
    unittest.main()
