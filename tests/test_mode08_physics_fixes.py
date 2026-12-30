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


if __name__ == "__main__":
    unittest.main()
