# -*- coding: utf-8 -*-
"""Offline unit tests for Mode 08 Studio Neon Physics ASMR: containment, English-only UI/SEO, pentatonic polyphony cap, and LUFS."""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import audio_mastering as am  # noqa: E402
import auto_seo_pack as seo  # noqa: E402
import physics_hydrogen_render as phr  # noqa: E402
import qc_gate as qg  # noqa: E402
import send_to_telegram as stg  # noqa: E402
import shared_media_core as smc  # noqa: E402


def _jpg_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


_NODE_HARNESS = r"""
const fs = require('fs');
const payload = JSON.parse(fs.readFileSync(0, 'utf8'));
const texts = new Set();
const makeGrad = () => ({ addColorStop() {} });
const makeCtx = () => ({
  save() {}, restore() {}, translate() {}, scale() {}, clip() {},
  beginPath() {}, closePath() {}, moveTo() {}, lineTo() {}, arc() {}, arcTo() {}, rect() {},
  fill() {}, stroke() {}, fillRect() {}, clearRect() {}, drawImage() {},
  createRadialGradient: makeGrad, createLinearGradient: makeGrad,
  fillText(t) { texts.add(String(t)); },
  strokeText(t) { texts.add(String(t)); },
  set fillStyle(v) {}, set strokeStyle(v) {}, set lineWidth(v) {}, set lineCap(v) {},
  set font(v) {}, set textAlign(v) {}, set textBaseline(v) {}, set globalAlpha(v) {},
});
global.document = {
  createElement() { return { width: 0, height: 0, getContext: makeCtx }; }
};
global.window = {};
eval(payload.js);
const sfxLog = [];
const sfx = {
  note(f, d, g, p) { sfxLog.push({ type: 'note', freq: f, dur: d, gain: g, pan: p }); },
  chord(f, g, p) { sfxLog.push({ type: 'chord', freq: f, gain: g, pan: p }); },
  bass(g) { sfxLog.push({ type: 'bass', gain: g }); },
  shatter(g) { sfxLog.push({ type: 'shatter', gain: g }); },
  tick(g) { sfxLog.push({ type: 'tick', gain: g }); },
};
const ctx = makeCtx();
window.initGame(payload.W, payload.H, payload.seed, payload.dur, payload.hook);
const fps = 30;
const dt = 1 / fps;
const frames = payload.dur * fps;
for (let i = 0; i < frames; i++) {
  window.stepAndDraw(ctx, i * dt, dt, i, sfx);
}
console.log(JSON.stringify({
  dbg: window.__DEBUG_STATE__(),
  texts: Array.from(texts),
  sfxCount: sfxLog.length,
}));
"""


class TestMode08PhysicsFixes(unittest.TestCase):
    def test_default_portrait_resolution_is_1080x1920(self) -> None:
        self.assertEqual(phr.W, 1080)
        self.assertEqual(phr.H, 1920)
        self.assertIn("_scale = Math.min(W, H) / 720.0", phr.FALLBACK_JS)
        self.assertNotIn("?!", phr.FALLBACK_JS)

    def test_check_physics_frames_active_rejects_blank_and_static_and_accepts_motion(self) -> None:
        blank_frames = []
        for _ in range(4):
            im = Image.new("RGB", (360, 640), (10, 12, 20))
            dr = ImageDraw.Draw(im)
            dr.rectangle([(80, 20), (280, 60)], fill=(255, 255, 255))
            blank_frames.append(_jpg_bytes(im))
        ok_blank, reason_blank = phr._check_physics_frames_active(blank_frames)
        self.assertFalse(ok_blank)
        self.assertTrue(reason_blank)

        static_im = Image.new("RGB", (360, 640), (15, 20, 40))
        dr = ImageDraw.Draw(static_im)
        dr.ellipse([(80, 200), (280, 400)], outline=(0, 245, 255), width=8)
        static_bytes = _jpg_bytes(static_im)
        ok_static, reason_static = phr._check_physics_frames_active([static_bytes] * 4)
        self.assertFalse(ok_static)
        self.assertTrue(reason_static)

        anim_frames = []
        for idx in range(4):
            im = Image.new("RGB", (360, 640), (15, 20, 40))
            dr = ImageDraw.Draw(im)
            dr.ellipse([(70, 190), (290, 410)], outline=(0, 245, 255), width=8)
            bx = 110 + idx * 45
            by = 250 + idx * 25
            dr.ellipse([(bx, by), (bx + 40, by + 40)], fill=(255, 240, 100))
            anim_frames.append(_jpg_bytes(im))
        ok_anim, reason_anim = phr._check_physics_frames_active(anim_frames)
        self.assertTrue(ok_anim, f"Expected animated frames to pass, got: {reason_anim}")

    def test_studio_templates_boundary_clamping_anti_pileup_and_english_ui(self) -> None:
        if not shutil.which("node"):
            self.skipTest("node required for JS physics simulation check")

        cases = (
            ("MULTIPLY_DROP", "cyber_cyan", "Wait For 400 Balls..."),
            ("BOUNCING_RING", "aurora_violet", "Can It Escape 8 Rings?"),
            ("BATTLE_ARENA", "emerald_neon", "Cyan vs Magenta Clash"),
        )
        for tpl, pal, hook in cases:
            with self.subTest(template=tpl):
                js = phr.build_studio_game_js(tpl, pal)
                self.assertIsNone(phr.THAI_CHAR_RE.search(js))
                proc = subprocess.run(
                    ["node", "-e", _NODE_HARNESS],
                    input=json.dumps({"js": js, "W": 1080, "H": 1920, "seed": 33984, "dur": 30, "hook": hook}),
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(proc.returncode, 0, f"{tpl} JS error: {proc.stderr}")
                out = json.loads(proc.stdout)
                dbg = out["dbg"]
                texts = out["texts"]
                self.assertEqual(dbg["hudViolations"], 0, dbg)
                self.assertEqual(dbg["wallViolations"], 0, dbg)
                self.assertEqual(dbg["floorViolations"], 0, dbg)
                self.assertLessEqual(dbg["maxSpeedObserved"], dbg["maxSpeedLimit"] * 1.02, dbg)
                self.assertLessEqual(dbg["maxActiveBallsObserved"], 120, dbg)
                self.assertGreater(out["sfxCount"], 10)
                joined = "\n".join(texts)
                self.assertIsNone(phr.THAI_CHAR_RE.search(joined), f"Found Thai in {tpl} UI: {texts}")
                if tpl == "MULTIPLY_DROP":
                    self.assertGreaterEqual(dbg["totalBalls"], 150, dbg)
                    self.assertGreater(dbg["score"], 0, dbg)
                    self.assertGreater(dbg["slotHits"], 0, dbg)
                    self.assertIn("BALLS:", joined)
                    self.assertIn("SCORE:", joined)
                    self.assertIn("x10", joined)

    def test_english_only_mode08_seo_and_qc_caption_guard(self) -> None:
        self.assertEqual(
            phr.enforce_english_only("สวัสดี Neon Drop!!??"),
            "Neon Drop",
        )
        self.assertEqual(
            phr.enforce_english_only("สวัสดีครับ", fallback="Wait For 400 Balls..."),
            "Wait For 400 Balls...",
        )

        # 1) Offline fallback for Mode 08 must be 100% English with required viral hashtags
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            with mock.patch.dict(os.environ, {}, clear=True):
                res = seo.generate_seo_pack(
                    "physics_hydrogen_123",
                    "ทดสอบ Neon Plinko Drop",
                    out_dir,
                    mode="08",
                    keys=[],
                )
            cap_txt = Path(res["caption_path"]).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"[\u0E00-\u0E7F]", cap_txt), cap_txt)
            for tag in ("#oddlysatisfying", "#physics", "#asmr", "#simulation", "#shorts"):
                self.assertIn(tag, cap_txt.lower(), cap_txt)
            _, issues_ok = qg.check_caption_and_meta(res["caption_path"], mode="08")
            self.assertEqual(issues_ok, [], issues_ok)

            # 2) Even if Gemini leaks Thai, normalizer strips it cleanly
            leaked = {
                "youtube_shorts": {
                    "title": "บอลเด้ง Neon Plinko??",
                    "caption": "ดูจนจบ!! Neon cascade wins!",
                    "hashtags": ["#ฟิสิกส์", "#oddlysatisfying", "#physics"],
                },
                "tiktok": {
                    "caption": "ช่องไหนชนะ?? Which slot wins!",
                    "hashtags": ["#เกมฟิสิกส์", "#asmr"],
                },
                "facebook_reels": {
                    "caption": "เปิดเสียงฟัง Turn sound ON for ASMR!",
                    "hashtags": ["#simulation"],
                },
            }
            norm = seo.normalize_seo_pack(leaked, episode="EP_08", title="เกม Neon Drop", mode="08")
            norm_cap = seo.format_caption_txt(norm)
            self.assertIsNone(re.search(r"[\u0E00-\u0E7F]", norm_cap), norm_cap)
            for tag in ("#oddlysatisfying", "#physics", "#asmr", "#simulation", "#shorts"):
                self.assertIn(tag, norm_cap.lower())

            # 3) QC gate rejects any Thai caption in Mode 08
            bad_cap = out_dir / "bad_08_caption.txt"
            bad_cap.write_text(
                "=== YOUTUBE SHORTS ===\nเกมฟิสิกส์ #Shorts\n=== TIKTOK ===\nhi\n=== FACEBOOK REELS ===\nhi\n",
                encoding="utf-8",
            )
            _, bad_issues = qg.check_caption_and_meta(bad_cap, mode="08")
            self.assertTrue(any("ภาษาอังกฤษ" in msg for msg in bad_issues), bad_issues)

    def test_pentatonic_quantize_and_polyphony_cap(self) -> None:
        for raw_f in (111.0, 275.0, 412.5, 610.0, 999.0, 2300.0):
            qf = phr.quantize_pentatonic_freq(raw_f)
            self.assertIn(qf, phr.PENTATONIC_SCALE_HZ)

        burst = [
            {"t": 1.0 + i * 0.005, "type": "note", "freq": 300.0 + i * 7, "dur": 0.30, "gain": 0.25}
            for i in range(200)
        ]
        capped = phr.enforce_polyphony_cap(burst, max_polyphony=7, min_note_gap_sec=0.035, max_chord_polyphony=8)
        self.assertLess(len(capped), len(burst))
        for ev in capped:
            t0 = ev["t"]
            concurrent = sum(1 for o in capped if o["t"] <= t0 < (o["t"] + o["dur"]))
            self.assertLessEqual(concurrent, 8)

    def test_synthesize_audio_eliminates_long_silence_gaps_and_hits_lufs(self) -> None:
        sparse_events = [
            {"t": 0.0, "type": "note", "freq": 440.0, "dur": 0.24, "gain": 0.25},
            {"t": 12.0, "type": "chord", "freq": 523.25, "dur": 0.50, "gain": 0.28},
            {"t": 22.0, "type": "note", "freq": 523.25, "dur": 0.24, "gain": 0.25},
            {"t": 28.0, "type": "bass", "gain": 0.30},
        ]
        filled = phr.ensure_continuous_sfx_events(sparse_events, 30.0, max_gap_sec=2.0)
        self.assertGreater(len(filled), len(sparse_events))

        with tempfile.TemporaryDirectory() as td:
            wav_p = Path(td) / "out.wav"
            phr.synthesize_audio_from_events(sparse_events, 30.0, wav_p)
            self.assertTrue(wav_p.is_file() and wav_p.stat().st_size > 1_000_000)
            if not shutil.which("ffmpeg"):
                self.skipTest("ffmpeg required for silencedetect/LUFS verification")

            r = subprocess.run(
                [
                    "ffmpeg", "-hide_banner", "-nostats", "-i", str(wav_p),
                    "-af", "silencedetect=noise=-45dB:d=3.0",
                    "-f", "null", "-",
                ],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn("silence_duration", r.stderr)

            master_wav = Path(td) / "master.wav"
            am.normalize_and_duck_audio(
                wav_p,
                master_wav,
                bgm_path=None,
                auto_pick_bgm=False,
                target_lufs=-14.5,
                true_peak_db=-1.5,
                two_pass_linear=True,
                compress_transients=True,
                trim_opening_silence=True,
            )
            st = am._measure_loudnorm_stats(master_wav, target_lufs=-14.5, true_peak_db=-1.5, detect_opening=True)
            self.assertIsNotNone(st)
            self.assertGreaterEqual(st["input_i"], -16.0, st)
            self.assertLessEqual(st["input_i"], -14.0, st)
            self.assertLessEqual(st["input_tp"], -1.0, st)
            self.assertLessEqual(st.get("opening_silence_sec", 0.0), 0.5, st)

    def test_workflows_install_pythainlp_and_use_physics_title(self) -> None:
        wf08_raw = (ROOT / ".github" / "workflows" / "arcade_asmr_factory.yml").read_text(encoding="utf-8")
        wf08 = yaml.safe_load(wf08_raw)
        self.assertIn("jobs", wf08)
        for job_name in ("run_math_battle", "run_physics_game", "run_cooking_asmr"):
            steps_txt = "\n".join(str(st.get("run", "")) for st in wf08["jobs"][job_name]["steps"])
            self.assertIn("pythainlp", steps_txt, f"Missing pythainlp in {job_name}")
        post_steps = [
            st for st in wf08["jobs"]["run_physics_game"]["steps"] if "Post-Production Suite" in str(st.get("name", ""))
        ]
        self.assertTrue(post_steps)
        self.assertIn("PHYSICS_TITLE", str(post_steps[0].get("env", {}).get("CLIP_TITLE", "")))

        wf92_raw = (ROOT / ".github" / "workflows" / "auto_compilation.yml").read_text(encoding="utf-8")
        wf92 = yaml.safe_load(wf92_raw)
        steps92 = "\n".join(str(st.get("run", "")) for st in wf92["jobs"]["compile"]["steps"])
        self.assertIn("pythainlp", steps92)

    def test_mode08_canvas_and_encode_aspect_ratio_contract(self) -> None:
        self.assertEqual((phr.W, phr.H), (1080, 1920))
        self.assertIn('width: __W__px; height: __H__px;', phr.HTML_SHELL)
        self.assertIn('<canvas id="c" width="__W__" height="__H__"></canvas>', phr.HTML_SHELL)

        for tpl in ("MULTIPLY_DROP", "BOUNCING_RING", "BATTLE_ARENA"):
            js = phr.build_studio_game_js(tpl, "cyber_cyan")
            self.assertNotIn("ctx.scale(", js, f"Non-uniform ctx.scale found in {tpl}")
            self.assertIn("_scale = Math.min(W, H) / 720.0", js)

        src = (SCRIPTS / "physics_hydrogen_render.py").read_text(encoding="utf-8")
        self.assertIn("device_scale_factor=1", src)
        self.assertIn('in_range=full:out_range=tv,format=yuv420p,setsar=1,setdar={dar_str}', src)
        self.assertIn('"-map_metadata", "-1"', src)
        self.assertIn('"-color_range", "tv"', src)
        self.assertIn('"-colorspace", "bt709"', src)

        if shutil.which("ffmpeg") and shutil.which("ffprobe"):
            with tempfile.TemporaryDirectory() as td:
                mp4 = Path(td) / "mode08_9x16.mp4"
                jpg = _jpg_bytes(Image.new("RGB", (1080, 1920), (16, 28, 60)))
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-v", "error",
                        "-f", "image2pipe", "-vcodec", "mjpeg", "-r", "30", "-i", "-",
                        "-vf", "scale=1080:1920:in_range=full:out_range=tv,format=yuv420p,setsar=1,setdar=9/16",
                        "-map_metadata", "-1",
                        "-c:v", "libx264", "-preset", "ultrafast",
                        "-color_range", "tv", "-colorspace", "bt709",
                        "-color_primaries", "bt709", "-color_trc", "bt709",
                        "-pix_fmt", "yuv420p",
                        str(mp4),
                    ],
                    input=jpg * 30,
                    check=True,
                    timeout=30,
                )
                probe = subprocess.run(
                    [
                        "ffprobe", "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "stream=width,height,sample_aspect_ratio,display_aspect_ratio,pix_fmt",
                        "-of", "json", str(mp4),
                    ],
                    capture_output=True, text=True, check=True, timeout=20,
                )
                st0 = json.loads(probe.stdout)["streams"][0]
                self.assertEqual(st0["width"], 1080)
                self.assertEqual(st0["height"], 1920)
                self.assertEqual(st0["sample_aspect_ratio"], "1:1")
                self.assertEqual(st0["display_aspect_ratio"], "9:16")
                self.assertEqual(st0["pix_fmt"], "yuv420p")
                self.assertEqual(stg.ffprobe_video_meta(mp4), (1080, 1920, 1))
                self.assertEqual(smc.ffprobe_video_meta(mp4), (1080, 1920, 1))

    def test_ffprobe_video_meta_handles_side_data_list_and_sendvideo_payload(self) -> None:
        portrait_json = json.dumps({
            "streams": [{
                "width": 1080,
                "height": 1920,
                "duration": "30.000000",
                "side_data_list": [{"side_data_type": "ICC Profile"}],
            }],
            "format": {"duration": "30.000000"},
        })
        landscape_json = json.dumps({
            "streams": [{
                "width": 1280,
                "height": 720,
                "duration": "45.400000",
                "side_data_list": [{"side_data_type": "ICC Profile"}],
            }],
            "format": {"duration": "45.400000"},
        })
        with mock.patch("send_to_telegram.subprocess.run") as m_run:
            m_run.return_value = subprocess.CompletedProcess([], 0, stdout=portrait_json, stderr="")
            self.assertEqual(stg.ffprobe_video_meta(Path("dummy.mp4")), (1080, 1920, 30))
            cmd_used = m_run.call_args[0][0]
            self.assertIn("json", cmd_used)

        with mock.patch("shared_media_core.subprocess.run") as m_run:
            m_run.return_value = subprocess.CompletedProcess([], 0, stdout=landscape_json, stderr="")
            self.assertEqual(smc.ffprobe_video_meta(Path("land.mp4")), (1280, 720, 45))
            m_run.return_value = subprocess.CompletedProcess([], 0, stdout=portrait_json, stderr="")
            self.assertEqual(smc.ffprobe_video_meta(Path("port.mp4")), (1080, 1920, 30))

        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "physics_hydrogen_999.mp4"
            mp4.write_bytes(b"\x00" * 50_000)

            fake_resp = mock.MagicMock(status_code=200)
            fake_resp.json.return_value = {"ok": True}

            with mock.patch.object(stg, "VIDEO_FILE_HINT", str(mp4)), \
                 mock.patch.object(stg, "ANIME_BOT_TOKEN", "tok_test"), \
                 mock.patch.object(stg, "ANIME_CHAT_ID", "chat_test"), \
                 mock.patch.object(stg, "PHYSICS_BOT_TOKEN", "tok_phys"), \
                 mock.patch.object(stg, "PHYSICS_CHAT_ID", "chat_phys"), \
                 mock.patch.object(stg, "TELEGRAM_TARGET", "PHYSICS"), \
                 mock.patch("send_to_telegram.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=portrait_json, stderr="")), \
                 mock.patch("send_to_telegram.requests.post", return_value=fake_resp) as m_post, \
                 mock.patch("production_delivery.load_delivery_bundle", return_value={}):
                stg.main()
                sent_data = m_post.call_args.kwargs["data"]
                self.assertEqual(sent_data["width"], "1080")
                self.assertEqual(sent_data["height"], "1920")
                self.assertEqual(sent_data["duration"], "30")
                self.assertEqual(sent_data["supports_streaming"], "true")

            with mock.patch("shared_media_core.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=portrait_json, stderr="")), \
                 mock.patch.object(smc, "make_tg_thumbnail", return_value=None), \
                 mock.patch("shared_media_core.requests.post", return_value=fake_resp) as m_smc_post:
                ok = smc.send_telegram_video(mp4, "cap", "tok_phys", "chat_phys")
                self.assertTrue(ok)
                smc_data = m_smc_post.call_args.kwargs["data"]
                self.assertEqual(smc_data["width"], "1080")
                self.assertEqual(smc_data["height"], "1920")
                self.assertEqual(smc_data["duration"], "30")
                self.assertEqual(smc_data["supports_streaming"], "true")

    def test_arcade_engine_4_modes_climax_english_and_watermark(self) -> None:
        if not shutil.which("node"):
            self.skipTest("node required for headless arcade physics simulation")

        eng_dir = ROOT / "engine" / "physics_arcade"
        core_src = (eng_dir / "core.js").read_text(encoding="utf-8")
        self.assertIn("globalCompositeOperation", core_src)
        self.assertIn("shadowBlur", core_src)
        self.assertIn("destination-out", core_src)
        self.assertIn("@wureqphysics", core_src)

        for mode in phr.ARCADE_GAME_MODES:
            with self.subTest(game_mode=mode):
                plan = phr.search_climax_seed(mode, fps=60, seed_base=42001, max_attempts=64)
                self.assertTrue(plan["ok"], plan)
                self.assertGreaterEqual(plan["durationSec"], 22.0, plan)
                self.assertLessEqual(plan["durationSec"], 34.0, plan)
                self.assertGreaterEqual(plan["eventsCount"], 25, plan)

                dbg = plan["telemetry"]
                self.assertEqual(dbg["hudViolations"], 0, dbg)
                self.assertEqual(dbg["wallViolations"], 0, dbg)
                self.assertEqual(dbg["floorViolations"], 0, dbg)

                texts = dbg["texts"]
                self.assertIn("@wureqphysics", texts, f"Missing @wureqphysics in {mode}")
                blob = "\n".join(texts + [plan["title"], plan["caption"], plan["summary"]])
                self.assertIsNone(phr.THAI_CHAR_RE.search(blob), f"Thai leaked in {mode}: {blob}")

                if mode in ("ring_escape", "escaping_rings_timer"):
                    self.assertEqual(dbg["ringsCleared"], 20, dbg)
                    self.assertGreaterEqual(dbg["escapedWith"], 0.10, dbg)
                    self.assertLessEqual(dbg["escapedWith"], 0.80, dbg)
                    self.assertIn("CAN IT ESCAPE?", texts)
                    self.assertIn("20 RINGS IN 20 SECONDS", texts)
                    self.assertIn("ESCAPED!", texts)
                elif mode == "exp_wall_race":
                    self.assertEqual(dbg["winner"], "3X", dbg)
                    self.assertEqual(dbg["passiveDrainEvents"], 0, dbg)
                    self.assertTrue(dbg["collisionDriven"], dbg)
                    self.assertGreaterEqual(dbg["overtakeWall"], 29, dbg)
                    self.assertLessEqual(dbg["overtakeWall"], 30, dbg)
                    self.assertEqual(dbg["rightWalls"], 30, dbg)
                    self.assertIn("3X TEAM WINS!", texts)
                elif mode == "growing_ball_duel":
                    self.assertIn(dbg["winner"], ("CYAN", "MAGENTA"), dbg)
                    self.assertGreaterEqual(dbg["totalClashes"], 4, dbg)
                    self.assertIn("GROWING BALL DUEL", texts)
                    self.assertIn(f"{dbg['winner']} WINS!", texts)

                wm = dbg.get("watermark")
                self.assertIsInstance(wm, dict, f"Missing watermark state in {mode}")
                self.assertEqual(wm["text"], "@wureqphysics")
                self.assertEqual(wm["w"], 300)
                self.assertGreaterEqual(wm["opacity"], 0.38)
                self.assertLessEqual(wm["opacity"], 0.46)
                self.assertGreaterEqual(wm["speed"], 85.0)
                self.assertLessEqual(wm["speed"], 110.0)
                self.assertGreaterEqual(wm["bounces"], 1, f"Expected watermark to bounce at least once in {mode}: {wm}")
                self.assertGreaterEqual(wm["x"], wm["minX"])
                self.assertLessEqual(wm["x"], wm["maxX"])
                self.assertGreaterEqual(wm["y"], wm["minY"])
                self.assertLessEqual(wm["y"], wm["maxY"])

        self.assertEqual(
            phr.ARCADE_GAME_MODES,
            ("exp_wall_race", "ring_escape", "growing_ball_duel"),
        )
        self.assertNotIn("ramp_rank_drop", phr.ARCADE_GAME_MODES)
        self.assertNotEqual(phr.resolve_arcade_game_mode("ramp_rank_drop"), "ramp_rank_drop")

    def test_dvd_bouncing_watermark_physics_color_and_bounds(self) -> None:
        if not shutil.which("node"):
            self.skipTest("node required for DVD watermark simulation test")

        eng_dir = ROOT / "engine" / "physics_arcade"
        for theme_file in (
            "theme_escaping_rings.js",
            "theme_exp_wall_race.js",
            "theme_growing_ball_duel.js",
        ):
            src = (eng_dir / theme_file).read_text(encoding="utf-8")
            wm_idx = src.find("rt.drawWatermark(ctx);")
            hud_idx = src.find("rt.drawGlowText(ctx,", wm_idx + 1)
            self.assertGreater(wm_idx, 0, f"Missing rt.drawWatermark(ctx) in {theme_file}")
            self.assertGreater(hud_idx, wm_idx, f"Watermark must be drawn before Top HUD in {theme_file}")

        wall_src = (eng_dir / "theme_exp_wall_race.js").read_text(encoding="utf-8")
        self.assertNotIn("damageForSide", wall_src)
        self.assertIn("damagePerHit = teamPower / visibleBallCount", wall_src)
        self.assertIn("recoilY", wall_src)

        node_script = r"""
const Core = require("./engine/physics_arcade/core.js");
const rtA = Core.createRuntime({ mode: "escaping_rings_timer", width: 1080, height: 1920, fps: 60, seed: 42001, headless: true });
const rtB = Core.createRuntime({ mode: "escaping_rings_timer", width: 1080, height: 1920, fps: 60, seed: 42001, headless: true });

const initA = rtA.getWatermarkState();
const initB = rtB.getWatermarkState();

const sidesHit = {};
const colorsSeen = {};
colorsSeen[initA.color] = true;

let prevBounces = 0;
let lastColor = initA.color;
let colorChangedOnBounce = true;
const dt = 1 / 60;
for (let i = 0; i < 60 * 60; i++) {
  const sA = rtA.updateWatermark(dt);
  rtB.updateWatermark(dt);
  if (sA.bounces > prevBounces) {
    sidesHit[sA.lastBounceSide] = true;
    if (sA.color === lastColor && Core.WATERMARK_COLORS.length > 1) {
      colorChangedOnBounce = false;
    }
    lastColor = sA.color;
    colorsSeen[sA.color] = true;
    prevBounces = sA.bounces;
  }
}

const endA = rtA.getWatermarkState();
const endB = rtB.getWatermarkState();
console.log(JSON.stringify({
  init: initA,
  end: endA,
  deterministic: initA.x === initB.x && initA.y === initB.y && endA.x === endB.x && endA.y === endB.y && endA.bounces === endB.bounces && endA.color === endB.color,
  sidesHit: Object.keys(sidesHit).sort(),
  colorsCount: Object.keys(colorsSeen).length,
  colorChangedOnBounce,
}));
"""
        proc = subprocess.run(
            ["node", "-e", node_script],
            cwd=str(ROOT),
            check=True,
            capture_output=True,
            text=True,
        )
        data = json.loads(proc.stdout.strip())
        self.assertTrue(data["deterministic"], data)
        self.assertNotEqual((data["init"]["x"], data["init"]["y"]), (data["end"]["x"], data["end"]["y"]))
        self.assertEqual(data["init"]["w"], 300)
        self.assertGreaterEqual(data["init"]["opacity"], 0.38)
        self.assertLessEqual(data["init"]["opacity"], 0.46)
        self.assertGreaterEqual(data["init"]["speed"], 85.0)
        self.assertLessEqual(data["init"]["speed"], 110.0)
        self.assertEqual(data["sidesHit"], ["bottom", "left", "right", "top"], data)
        self.assertGreaterEqual(data["colorsCount"], 2, data)
        self.assertTrue(data["colorChangedOnBounce"], data)
        self.assertGreaterEqual(data["end"]["bounces"], 4, data)

    def test_arcade_engine_playwright_renders_1080x1920_active_frames(self) -> None:
        if phr.sync_playwright is None:
            self.skipTest("playwright required for Canvas2D render test")

        import base64

        html_file = ROOT / "engine" / "physics_arcade" / "index.html"
        jpegs = []
        wm_start = None
        wm_end = None
        with phr.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
            page = browser.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
            page.goto(html_file.resolve().as_uri(), wait_until="load")
            boot = page.evaluate(
                "(cfg) => window.initArcade(cfg)",
                {"mode": "escaping_rings_timer", "seed": 42001, "width": 1080, "height": 1920, "fps": 30, "params": {}},
            )
            self.assertTrue(boot["ok"])
            wm_start = page.evaluate("() => window.getWatermarkState()")
            for fr in range(65):
                page.evaluate("(d) => window.stepFrame(d)", 1.0 / 30.0)
                if fr in (0, 20, 40, 64):
                    url = page.evaluate("(q) => window.captureFrame(q)", 0.85)
                    self.assertTrue(url.startswith("data:image/jpeg;base64,"))
                    jpegs.append(base64.b64decode(url.split(",", 1)[1]))
            wm_end = page.evaluate("() => window.getWatermarkState()")
            events = page.evaluate("() => window.getEvents()")
            dbg = page.evaluate("() => window.getDebugState()")
            browser.close()

        ok, reason = phr._check_physics_frames_active(jpegs, expected_size=(1080, 1920))
        self.assertTrue(ok, reason)
        self.assertGreater(len(events), 0)
        self.assertIn("@wureqphysics", dbg["texts"])
        self.assertNotEqual((wm_start["x"], wm_start["y"]), (wm_end["x"], wm_end["y"]))

    def test_audio_synth_48khz_instruments_polyphony_and_mastering(self) -> None:
        import wave

        eng_dir = str(ROOT / "engine" / "physics_arcade")
        if eng_dir not in sys.path:
            sys.path.insert(0, eng_dir)
        import audio_synth as aus  # noqa: E402

        events = [
            {"t": 0.05, "type": "note", "instrument": "piano_glock", "midi": 69, "dur": 0.30, "gain": 0.24, "pan": 0.4},
            {"t": 0.40, "type": "note", "instrument": "kalimba_glock", "midi": 76, "dur": 0.28, "gain": 0.22, "pan": 0.6},
            {"t": 1.10, "type": "woodblock", "instrument": "woodblock_rimshot", "freq": 620, "dur": 0.09, "gain": 0.22, "pan": 0.3},
            {"t": 1.50, "type": "wall_break", "instrument": "woodblock_rimshot", "freq": 780, "dur": 0.22, "gain": 0.28, "pan": 0.7},
            {"t": 2.20, "type": "bouncy_synth", "instrument": "bouncy_synth", "midi": 72, "dur": 0.22, "gain": 0.24, "pan": 0.5},
            {"t": 3.00, "type": "new_best", "instrument": "bouncy_synth", "midi": 79, "dur": 0.45, "gain": 0.28, "pan": 0.5},
            {"t": 10.00, "type": "pitch_rise", "instrument": "bouncy_synth", "midi": 67, "dur": 1.10, "gain": 0.25, "pan": 0.5},
            {"t": 20.50, "type": "celebratory_chord", "instrument": "piano_glock", "midi": 72, "dur": 1.0, "gain": 0.34, "pan": 0.5},
        ]
        # Add 150-event dense burst to prove polyphony cap <= 8
        for i in range(150):
            events.append({"t": 5.0 + i * 0.004, "type": "note", "instrument": "piano_glock", "midi": 69 + (i % 12), "dur": 0.32, "gain": 0.20})

        with tempfile.TemporaryDirectory() as td:
            wav_p = Path(td) / "arcade_48k.wav"
            info = aus.synthesize_arcade_wav(events, 24.0, wav_p, sample_rate=48000, mode="escaping_rings_timer", max_polyphony=8)
            self.assertEqual(info["sample_rate"], 48000)
            self.assertEqual(info["channels"], 2)
            self.assertLessEqual(info["max_polyphony"], 8)
            with wave.open(str(wav_p), "rb") as wf:
                self.assertEqual(wf.getframerate(), 48000)
                self.assertEqual(wf.getnchannels(), 2)
                self.assertEqual(wf.getsampwidth(), 2)

            if not shutil.which("ffmpeg"):
                self.skipTest("ffmpeg required for LUFS/silencedetect verification")

            master_wav = Path(td) / "master_48k.wav"
            am.normalize_and_duck_audio(
                wav_p,
                master_wav,
                bgm_path=None,
                auto_pick_bgm=False,
                target_lufs=-14.5,
                true_peak_db=-1.5,
                sample_rate=48000,
                two_pass_linear=True,
                compress_transients=True,
                trim_opening_silence=True,
            )
            st = am._measure_loudnorm_stats(master_wav, target_lufs=-14.5, true_peak_db=-1.5, detect_opening=True)
            self.assertIsNotNone(st)
            self.assertGreaterEqual(st["input_i"], -16.0, st)
            self.assertLessEqual(st["input_i"], -14.0, st)
            self.assertLessEqual(st["input_tp"], -1.0, st)
            self.assertLessEqual(st.get("opening_silence_sec", 0.0), 0.5, st)

            sd = subprocess.run(
                ["ffmpeg", "-hide_banner", "-nostats", "-i", str(master_wav), "-af", "silencedetect=noise=-45dB:d=3.0", "-f", "null", "-"],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(sd.returncode, 0, sd.stderr)
            self.assertNotIn("silence_duration", sd.stderr)

    def test_telegram_sendvideo_payload_all_helpers(self) -> None:
        import production_delivery as pd  # noqa: E402
        import telegram_bot as tgb  # noqa: E402

        portrait_json = json.dumps({
            "streams": [{"width": 1080, "height": 1920, "duration": "28.4"}],
            "format": {"duration": "28.4"},
        })
        fake_resp = mock.MagicMock(status_code=200, ok=True)
        fake_resp.json.return_value = {"ok": True}

        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "clip.mp4"
            mp4.write_bytes(b"\x00" * 50_000)
            cap = Path(td) / "clip_caption.txt"
            cap.write_text("English caption #shorts", encoding="utf-8")

            # 1) production_delivery.send_video_to_telegram
            with (
                mock.patch("shared_media_core.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=portrait_json, stderr="")),
                mock.patch.object(smc, "make_tg_thumbnail", return_value=None),
                mock.patch("shared_media_core.requests.post", return_value=fake_resp) as m_post,
            ):
                ok = pd.send_video_to_telegram(mp4, "Test", bot_token="tok", chat_id="chat")
                self.assertTrue(ok)
                sent = m_post.call_args.kwargs["data"]
                self.assertEqual(sent["width"], "1080")
                self.assertEqual(sent["height"], "1920")
                self.assertEqual(sent["duration"], "28")
                self.assertEqual(sent["supports_streaming"], "true")

            # 2) deliver_companions_to_telegram uses English header for Mode 08
            bundle = {"mode": "08", "aspect_ratio": "9:16", "caption_path": str(cap)}
            with mock.patch("production_delivery.shared_media_core.send_telegram_document", return_value=True) as m_doc:
                pd.deliver_companions_to_telegram("EP08", bundle, bot_token="tok", chat_id="chat")
                doc_caption = m_doc.call_args[0][1]
                self.assertIsNone(phr.THAI_CHAR_RE.search(doc_caption), doc_caption)

            # 3) send_to_telegram fallback when ffprobe returns empty + thumbnail attachment
            fake_thumb = Path(td) / "thumb.jpg"
            fake_thumb.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 2000)
            with (
                mock.patch.object(stg, "VIDEO_FILE_HINT", str(mp4)),
                mock.patch.object(stg, "ANIME_BOT_TOKEN", "tok"),
                mock.patch.object(stg, "ANIME_CHAT_ID", "chat"),
                mock.patch.object(stg, "PHYSICS_BOT_TOKEN", "tok_p"),
                mock.patch.object(stg, "PHYSICS_CHAT_ID", "chat_p"),
                mock.patch.object(stg, "TELEGRAM_TARGET", "PHYSICS"),
                mock.patch.object(stg, "ASPECT_RATIO", "9:16"),
                mock.patch.object(stg, "ffprobe_video_meta", return_value=(0, 0, 27)),
                mock.patch.object(stg, "make_tg_thumbnail", return_value=fake_thumb),
                mock.patch("send_to_telegram.requests.post", return_value=fake_resp) as m_stg_post,
                mock.patch("production_delivery.load_delivery_bundle", return_value={}),
            ):
                stg.main()
                sd = m_stg_post.call_args.kwargs["data"]
                self.assertEqual((sd["width"], sd["height"], sd["duration"], sd["supports_streaming"]), ("1080", "1920", "27", "true"))
                self.assertIn("thumbnail", m_stg_post.call_args.kwargs["files"])

            # 4) telegram_bot.send_video always sends string width/height/duration/supports_streaming
            with (
                mock.patch.object(tgb, "TOKEN", "tok"),
                mock.patch.object(tgb, "CHAT_ID", "chat"),
                mock.patch("telegram_bot.subprocess.check_output", return_value=portrait_json),
                mock.patch("telegram_bot.requests.post", return_value=fake_resp) as m_bot_post,
            ):
                tgb.send_video(str(mp4), "cap")
                bd = m_bot_post.call_args.kwargs["data"]
                self.assertEqual((bd["width"], bd["height"], bd["duration"], bd["supports_streaming"]), ("1080", "1920", "28", "true"))

    def test_arcade_workflow_game_mode_and_free_defaults(self) -> None:
        wf_raw = (ROOT / ".github" / "workflows" / "arcade_asmr_factory.yml").read_text(encoding="utf-8")
        self.assertNotIn("HF_TOKEN", wf_raw)
        self.assertIn("fonts-inter", wf_raw)
        self.assertIn("fonts-montserrat", wf_raw)
        wf = yaml.safe_load(wf_raw)
        on_cfg = wf.get(True) if True in wf else wf.get("on", {})
        inputs = on_cfg["workflow_dispatch"]["inputs"]
        self.assertIn("game_mode", inputs)
        self.assertEqual(inputs["game_mode"]["default"], "random")
        for m in ("random",) + phr.ARCADE_GAME_MODES:
            self.assertIn(m, inputs["game_mode"]["options"])
        self.assertIs(inputs["use_paid_image"]["default"], False)
        run_steps = wf["jobs"]["run_physics_game"]["steps"]
        render_step = next(s for s in run_steps if "physics_hydrogen_render.py" in str(s.get("run", "")))
        self.assertIn("GAME_MODE", render_step.get("env", {}))

    def test_send_to_telegram_retries_transient_write_timeout(self) -> None:
        import requests as req_mod

        fake_ok = mock.MagicMock(status_code=200, ok=True)
        fake_ok.json.return_value = {
            "ok": True,
            "result": {"video": {"width": 1080, "height": 1920, "duration": 27}},
        }
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "clip.mp4"
            mp4.write_bytes(b"\x00" * 50_000)
            with (
                mock.patch.object(stg, "VIDEO_FILE_HINT", str(mp4)),
                mock.patch.object(stg, "ANIME_BOT_TOKEN", "tok"),
                mock.patch.object(stg, "ANIME_CHAT_ID", "chat"),
                mock.patch.object(stg, "PHYSICS_BOT_TOKEN", "tok_p"),
                mock.patch.object(stg, "PHYSICS_CHAT_ID", "chat_p"),
                mock.patch.object(stg, "TELEGRAM_TARGET", "PHYSICS"),
                mock.patch.object(stg, "ASPECT_RATIO", "9:16"),
                mock.patch.object(stg, "ffprobe_video_meta", return_value=(1080, 1920, 27)),
                mock.patch.object(stg, "make_tg_thumbnail", return_value=None),
                mock.patch("send_to_telegram.time.sleep") as m_sleep,
                mock.patch(
                    "send_to_telegram.requests.post",
                    side_effect=[req_mod.exceptions.ConnectionError("write timed out"), fake_ok],
                ) as m_post,
                mock.patch("production_delivery.load_delivery_bundle", return_value={}),
            ):
                stg.main()
                self.assertEqual(m_post.call_count, 2)
                m_sleep.assert_called_once_with(5)
                sent = m_post.call_args.kwargs["data"]
                self.assertEqual(sent["width"], "1080")
                self.assertEqual(sent["height"], "1920")
                self.assertEqual(sent["supports_streaming"], "true")
                self.assertEqual(m_post.call_args.kwargs["timeout"], (25, 90))

    def test_mode08_polish_retired_cleanup_and_honest_dropdowns(self) -> None:
        eng_dir = ROOT / "engine" / "physics_arcade"
        # 1) Retired legacy themes removed from disk, index.html, and headless_sim.mjs
        self.assertFalse((eng_dir / "theme_ramp_rank_drop.js").exists())
        self.assertFalse((eng_dir / "theme_mega_rings.js").exists())
        idx_html = (eng_dir / "index.html").read_text(encoding="utf-8")
        sim_mjs = (eng_dir / "headless_sim.mjs").read_text(encoding="utf-8")
        self.assertNotIn("theme_mega_rings.js", idx_html)
        self.assertNotIn("theme_mega_rings.js", sim_mjs)
        self.assertNotIn("theme_ramp_rank_drop.js", idx_html)
        self.assertNotIn("ramp_rank_drop", sim_mjs)

        # 2) Honest workflow dropdowns & preserved cron
        wf_raw = (ROOT / ".github" / "workflows" / "arcade_asmr_factory.yml").read_text(encoding="utf-8")
        wf = yaml.safe_load(wf_raw)
        on_cfg = wf.get(True) if True in wf else wf.get("on", {})
        crons = [str(item.get("cron", "")) for item in (on_cfg.get("schedule") or [])]
        self.assertIn("30 16 * * *", crons)
        inputs = on_cfg["workflow_dispatch"]["inputs"]
        style_opts = " ".join(str(x) for x in inputs["game_style"]["options"])
        for active_mode in ("random", "ring_escape", "exp_wall_race", "growing_ball_duel"):
            self.assertIn(active_mode, style_opts)
        for misleading in ("อัปเกรดอาวุธ", "จำลองสเกล", "พับกระดาษ"):
            self.assertNotIn(misleading, style_opts)

        self.assertEqual(phr.resolve_arcade_game_mode("random", "RING_ESCAPE"), "ring_escape")
        self.assertEqual(phr.resolve_arcade_game_mode("random", "EXP_WALL_RACE"), "exp_wall_race")
        self.assertEqual(phr.resolve_arcade_game_mode("random", "GROWING_BALL_DUEL"), "growing_ball_duel")

        # 3) Upgraded exp_wall_race & growing_ball_duel telemetry checks
        if shutil.which("node"):
            wall_plan = phr.search_climax_seed("exp_wall_race", fps=60, seed_base=42001, max_attempts=16)
            self.assertTrue(wall_plan["ok"], wall_plan)
            self.assertLess(wall_plan["eventsCount"], 500, wall_plan)
            self.assertTrue(wall_plan["telemetry"].get("slowMoTriggered"), wall_plan["telemetry"])
            self.assertGreater(wall_plan["telemetry"].get("maxCamZoom", 1.0), 1.04, wall_plan["telemetry"])

            duel_plan = phr.search_climax_seed("growing_ball_duel", fps=60, seed_base=42001, max_attempts=16)
            self.assertTrue(duel_plan["ok"], duel_plan)
            self.assertGreater(duel_plan["telemetry"].get("maxCamZoom", 1.0), 1.05, duel_plan["telemetry"])

    def test_math_battle_visual_primitives_and_audio_sanity_checks(self) -> None:
        import wave
        import generate_math_battle as gmb  # noqa: E402

        bg = gmb.make_background(248, 1168, gmb.W // 2, 16)
        self.assertEqual(bg.size, (gmb.W, gmb.H))
        self.assertEqual(bg.mode, "RGBA")

        sp = gmb.make_ball_sprite((0, 245, 255), 11)
        self.assertEqual(sp.mode, "RGBA")
        self.assertEqual(sp.width, sp.height)

        panel = gmb.make_barrier_panel(320, 48, (0, 245, 255), 0.5, flash=1, is_front=True)
        self.assertEqual(panel.mode, "RGBA")
        gmb.draw_glow_text(bg, (gmb.W // 2, 50), "2^n VS PRIME^2", gmb.load_font(32), glow_color=(56, 189, 248))

        with tempfile.TemporaryDirectory() as td:
            wav_ok = Path(td) / "battle_ok.wav"
            events = [
                (0.10, "hit", 0, 1),
                (0.60, "hit", 1, 2),
                (4.00, "break", 0, 0),
                (11.00, "riser", 0, 0),
                (13.50, "win", 1, 0),
            ]
            info = gmb.synthesize_audio(events, 16.0, wav_ok, sample_rate=48000)
            self.assertEqual(info["sample_rate"], 48000)
            sanity = gmb.validate_duration_and_audio(16.0, wav_ok)
            self.assertTrue(sanity["ok"])
            self.assertLessEqual(sanity["longest_silence_sec"], 3.0)

            # Out-of-bounds duration must raise
            with self.assertRaises(RuntimeError):
                gmb.validate_duration_and_audio(3.0, wav_ok)

            # Silent WAV must raise
            wav_silent = Path(td) / "silent.wav"
            with wave.open(str(wav_silent), "wb") as wf:
                wf.setnchannels(2)
                wf.setsampwidth(2)
                wf.setframerate(48000)
                wf.writeframes(b"\x00\x00" * 48000 * 12 * 2)
            with self.assertRaises(RuntimeError):
                gmb.validate_audio_wav(wav_silent)

    def test_mode08_audit_nvidia_wiring_16x9_pillarbox_cooking_aspect_and_clean_bgm_refs(self) -> None:
        stale_bgm_prefix = "/".join(("assets", "audio", "bgm"))
        # 1) All 3 jobs in Mode 08 workflow wire NVIDIA_API_KEY and keep Free-Only defaults
        wf_raw = (ROOT / ".github" / "workflows" / "arcade_asmr_factory.yml").read_text(encoding="utf-8")
        self.assertNotIn(stale_bgm_prefix, wf_raw)
        wf = yaml.safe_load(wf_raw)
        for job_name in ("run_math_battle", "run_physics_game", "run_cooking_asmr"):
            job_env = wf["jobs"][job_name].get("env") or {}
            self.assertEqual(job_env.get("NVIDIA_API_KEY"), "${{ secrets.NVIDIA_API_KEY }}", job_name)
            self.assertEqual(job_env.get("KEY_PRIORITY"), "FREE_ONLY", job_name)
            self.assertIn("false", str(job_env.get("USE_PAID_IMAGE", "")), job_name)

        # 2) Landscape 16:9 arcade render uses canonical 1080x1920 stage + 16:9 backdrop filter (never crashes headless_sim)
        phr_src = (SCRIPTS / "physics_hydrogen_render.py").read_text(encoding="utf-8")
        self.assertIn("stage_w, stage_h = (1080, 1920) if is_landscape else (eff_w, eff_h)", phr_src)
        self.assertIn("gblur=sigma=28", phr_src)

        # 3) stitch_cooking_asmr exports standard '9:16'/'16:9' aspect ratio tag for COOKING_ASPECT
        cook_src = (SCRIPTS / "stitch_cooking_asmr.py").read_text(encoding="utf-8")
        self.assertIn('aspect_ratio_tag = "9:16" if is_portrait else "16:9"', cook_src)
        self.assertIn('write_gh_env_multiline("COOKING_ASPECT", aspect_ratio_tag)', cook_src)

        # 4) Zero stale BGM directory references in build_audio_kit.py & assets/audio/CREDITS.md
        bak_src = (SCRIPTS / "build_audio_kit.py").read_text(encoding="utf-8")
        cred_src = (ROOT / "assets" / "audio" / "CREDITS.md").read_text(encoding="utf-8")
        self.assertNotIn(stale_bgm_prefix, bak_src)
        self.assertNotIn(stale_bgm_prefix, cred_src)
        import build_audio_kit as bak  # noqa: E402

        for _alias, (rel_p, _credit) in bak.BGM_SOURCE_MAP.items():
            self.assertTrue((ROOT / rel_p).is_file(), f"Missing canonical BGM: {rel_p}")


if __name__ == "__main__":
    unittest.main()
