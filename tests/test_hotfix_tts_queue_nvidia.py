# -*- coding: utf-8 -*-
"""
Unit tests for Hotfix + Missing Asset Queue + NVIDIA Wiring overhaul:
1. Mode 07 & Mode 12 TTS prompt hygiene (zero "Voice lock:" leaks, zero mid-word Thai hyphens)
   and audiobook_qc_agent._analyze_wav_health prompt-leak duration rejection.
2. Mode 07 `friend` male voice/label parity & clean borderless 2D character sprites.
3. Mode 12 dynamic Close-up/Two-shot/Wide framing cues & comic emotion pop-ins.
4. scripts/missing_assets_queue.py enqueue, deduplication, clear, and Telegram #General formatting.
5. NVIDIA_API_KEY wiring across all target image-generating workflows (and zero HF_TOKEN).
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import asset_scene_director as asd  # noqa: E402
import audiobook_qc_agent as qc  # noqa: E402
import missing_assets_queue as maq  # noqa: E402
import qc_2d_bundle  # noqa: E402
import shared_media_core as smc  # noqa: E402
from engine.cutout_drama import audio_mixer as am12  # noqa: E402
from engine.cutout_drama import scene_renderer as sr12  # noqa: E402


def _write_tone_wav(path: Path, dur_sec: float, sr: int = 24000, amp: float = 0.25, freq_hz: float = 120.0) -> None:
    t = np.linspace(0.0, dur_sec, int(sr * dur_sec), dtype=np.float32)
    pcm = (np.sin(2.0 * math.pi * freq_hz * t) * amp * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


class TestMode07AndMode12TtsHygieneAndQc(unittest.TestCase):
    def test_mode07_pure_thai_tts_no_voice_lock_leak(self) -> None:
        import shutil
        import subprocess

        captured: list[tuple[str, str]] = []
        af_captured: list[str] = []

        def fake_gem(text_th: str, voice_name: str, out_wav: Path, **kwargs) -> bool:
            captured.append((text_th, voice_name))
            _write_tone_wav(out_wav, 2.2)
            return True

        def fake_postproc(src_audio: Path, out_wav: Path, *, af_filter: str, **kwargs) -> None:
            af_captured.append(af_filter)
            shutil.copyfile(src_audio, out_wav)

        def fake_subproc(cmd, **kwargs):
            Path(cmd[-1]).write_bytes(b"ID3" + b"\x00" * 3000)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as td:
            out_mp3 = Path(td) / "s01.mp3"
            with (
                mock.patch.object(smc, "gemini_tts_with_cooldown", side_effect=fake_gem),
                mock.patch.object(smc, "postprocess_tts_to_wav", side_effect=fake_postproc),
                mock.patch.object(asd.subprocess, "run", side_effect=fake_subproc),
            ):
                ok, eng = asd._synthesize_scene_voice_mp3(
                    "เช้าวันจันทร์ในออฟฟิศ พนักงานทุกคนกำลังง่วงนอนกันหมดเลย",
                    out_mp3,
                    speaker="friend",
                )
            self.assertTrue(ok, f"Expected Mode 07 TTS success, got {eng}")
            self.assertEqual(eng, "gemini:Orus")
            self.assertEqual(len(captured), 1)
            self.assertEqual(len(af_captured), 1)
            self.assertIn("loudnorm", af_captured[0])
            self.assertIn("highpass", af_captured[0])
            sent_text, sent_voice = captured[0]
            self.assertEqual(sent_voice, "Orus")
            self.assertNotIn("Voice lock", sent_text)
            self.assertNotIn("STRICTLY", sent_text)
            self.assertNotIn("NEVER", sent_text)
            self.assertIsNone(re.search(r"[\u0E00-\u0E7F]-[\u0E00-\u0E7F]", sent_text))

    def test_mode12_prompt_hygiene_and_zero_thai_midword_hyphens(self) -> None:
        for spk, ltype in (("narrator", "narration"), ("pete", "dialogue"), ("may", "dialogue")):
            prompt = am12.build_gemini_tts_prompt(
                "เฮ้ย กระดาษคำตอบแดงเถือก สอบทีแคส TGAT TPAT A-Level ม.6 เหลือสามสิบวัน",
                speaker=spk,
                mood="tense_clock",
                emotion="shock",
                line_type=ltype,
            )
            self.assertNotIn("Voice lock:", prompt)
            self.assertNotIn("STRICTLY", prompt)
            self.assertNotIn("NEVER", prompt)
            # Header must be clean & short (<= 12 words before colon+newline)
            header, body = prompt.split(":\n", 1)
            self.assertLessEqual(len(header.split()), 12, f"Header too bloated: {header!r}")
            self.assertIn("Thai", header)
            # Zero artificial hyphens inside Thai words
            self.assertIsNone(
                re.search(r"[\u0E00-\u0E7F]-[\u0E00-\u0E7F]", body),
                f"Found mid-word Thai hyphen in body: {body!r}",
            )

        norm = am12.normalize_mode12_tts_text("แดงเถือก ทีแคส TGAT TPAT A-Level ม.6 ม.5 ม.4")
        self.assertIsNone(re.search(r"[\u0E00-\u0E7F]-[\u0E00-\u0E7F]", norm))
        for expected in ("แดงเถือก", "ทีแคส", "ทีแกท", "ทีแพท", "เอเลเวล", "มอหก"):
            self.assertIn(expected, norm)

    def test_analyze_wav_health_rejects_prompt_leak_duration(self) -> None:
        short_thai = "เฮ้ย กระดาษคำตอบแดงเถือก"  # ~22 chars -> natural ~2s, prompt leak ~12s
        with tempfile.TemporaryDirectory() as td:
            good_wav = Path(td) / "good.wav"
            leak_wav = Path(td) / "leak.wav"
            _write_tone_wav(good_wav, 2.4)
            _write_tone_wav(leak_wav, 12.5)

            for prof in ("MODE07", "MODE12", ""):
                ok_g, r_g, _ = qc._analyze_wav_health(good_wav, short_thai, qc_profile=prof)
                self.assertTrue(ok_g, f"Expected natural clip to pass ({prof}): {r_g}")
                ok_l, r_l, _ = qc._analyze_wav_health(leak_wav, short_thai, qc_profile=prof)
                self.assertFalse(ok_l, f"Expected 12.5s prompt-leak clip to be rejected ({prof})")
                self.assertIn("ยาวผิดปกติ", r_l)

    def test_mode12_hard_qc_block_when_offline_disallowed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_wav = Path(td) / "blocked.wav"
            with (
                mock.patch.object(am12, "_synthesize_gemini_tts_shot", return_value=None),
                mock.patch.object(am12, "_edge_tts_save", side_effect=RuntimeError("edge offline")),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    am12.synthesize_shot_voice(
                        "ทดสอบล็อกคิวซีเสียงพัง",
                        speaker="pete",
                        out_wav=out_wav,
                        allow_offline_fallback=False,
                        line_type="dialogue",
                    )
                self.assertIn("QC BLOCK", str(ctx.exception))


class TestMode07GenderParityAndBorderlessSprites(unittest.TestCase):
    def test_friend_is_strictly_male_and_female_only_when_female_cast(self) -> None:
        friend_prof = asd.SHADIAN_VOICE_CAST["friend"]
        self.assertEqual(friend_prof["gender"], "male")
        self.assertEqual(friend_prof["voice"], "Orus")
        self.assertEqual(friend_prof["edge_voice"], "th-TH-NiwatNeural")
        self.assertNotEqual(friend_prof["label"], "เมย์")
        self.assertNotEqual(friend_prof["voice"], "Aoede")

        spk_f, prof_f = asd.resolve_shadian_speaker_voice("friend")
        self.assertEqual(spk_f, "friend")
        self.assertEqual(prof_f["gender"], "male")

        # Actual female role gets female voice & label
        spk_may, prof_may = asd.resolve_shadian_speaker_voice("may")
        self.assertEqual(spk_may, "may")
        self.assertEqual(prof_may["gender"], "female")
        self.assertEqual(prof_may["voice"], "Aoede")

    def test_all_2d_character_sprites_pass_alpha_qc_with_no_chunky_white_halo(self) -> None:
        from PIL import Image

        char_pngs = sorted(
            list((ROOT / "assets" / "sprites" / "m06").glob("*.png"))
            + list((ROOT / "assets" / "sprites" / "m07").glob("*.png"))
        )
        self.assertGreaterEqual(len(char_pngs), 30)
        for p in char_pngs:
            errs = qc_2d_bundle.check_character_png(p)
            self.assertEqual(errs, [], f"{p.name} failed alpha QC: {errs}")
            arr = np.asarray(Image.open(p).convert("RGBA"))
            # Border rim pixels directly adjacent to transparent exterior must NOT be solid pure white sticker
            a = arr[:, :, 3]
            ext = a == 0
            adj = np.zeros_like(ext)
            adj[1:, :] |= ext[:-1, :]
            adj[:-1, :] |= ext[1:, :]
            adj[:, 1:] |= ext[:, :-1]
            adj[:, :-1] |= ext[:, 1:]
            rim = adj & (a > 240)
            if np.any(rim):
                rgb_rim = arr[rim, :3]
                pure_white_rim = (rgb_rim[:, 0] > 245) & (rgb_rim[:, 1] > 245) & (rgb_rim[:, 2] > 245)
                self.assertLess(
                    float(pure_white_rim.mean()),
                    0.08,
                    f"{p.name} still appears to have a white sticker rim ({pure_white_rim.mean()*100:.1f}%)",
                )


class TestMode12DynamicFramingAndWorkflowNvidiaWiring(unittest.TestCase):
    def test_mode12_dynamic_closeup_framing_and_comic_emotion_fx(self) -> None:
        chapter_tl = {
            "chapter_id": 1,
            "title": "บทที่ 1",
            "shots": [
                {
                    "shot_id": "ch01_s01",
                    "template": "group_classroom_pan",
                    "characters": [
                        {"id": "pete", "emotion": "neutral", "slot": "left"},
                        {"id": "may", "emotion": "neutral", "slot": "right"},
                        {"id": "ton", "emotion": "neutral", "slot": "left"},
                        {"id": "kru_somchai", "emotion": "neutral", "slot": "right"},
                    ],
                    "lines": [
                        {"speaker": "narrator", "type": "narration", "text": "เปิดฉากห้องเรียน", "emotion": "neutral", "start_sec": 0.0, "end_sec": 3.0},
                        {"speaker": "pete", "type": "dialogue", "text": "เฮ้ย เกิดอะไรขึ้น", "emotion": "shock", "start_sec": 3.2, "end_sec": 5.5},
                        {"speaker": "may", "type": "dialogue", "text": "นายดูคะแนนสิ", "emotion": "smirk", "start_sec": 5.7, "end_sec": 8.0},
                        {"speaker": "ton", "type": "dialogue", "text": "โอ้โห แดงเถือกเลย", "emotion": "laugh", "start_sec": 8.2, "end_sec": 10.5},
                    ],
                }
            ],
        }
        prepared = sr12.prepare_stage_chapter_payload(chapter_tl)
        cues = prepared["shots"][0]["speaker_cues"]
        framings = [c["framing"] for c in cues]
        self.assertEqual(framings[0], "wide")
        self.assertEqual(framings[1], "closeup")
        self.assertEqual(framings[2], "closeup")
        self.assertEqual(framings[3], "two_shot")
        self.assertEqual(cues[1]["emotion_fx"], "bang")
        self.assertEqual(cues[2]["emotion_fx"], "spark")

        tpl = sr12.TEMPLATE_PATH.read_text(encoding="utf-8")
        self.assertIn("renderComicEmotionPop", tpl)
        self.assertIn("COMIC_FX_SVG", tpl)
        self.assertIn("comic-emotion-fx", tpl)
        self.assertIn("targetFrameScale = 1.26", tpl)

    def test_nvidia_api_key_wired_across_all_image_workflows_and_zero_hf_token(self) -> None:
        workflows = [
            "audiobook_factory.yml",
            "tripitaka_series.yml",
            "history_longform.yml",
            "psych_comedy_2d.yml",
            "dharma_friends_2d.yml",
            "shadian_2d_story.yml",
            "auto_anime_factory.yml",
            "dharma_studio.yml",
            "11_thai_mv_shorts.yml",
            "12_cutout_longform_drama.yml",
            "95_line_patch.yml",
            "96_system_health_check.yml",
        ]
        for wf in workflows:
            txt = (ROOT / ".github" / "workflows" / wf).read_text(encoding="utf-8")
            self.assertIn("NVIDIA_API_KEY: ${{ secrets.NVIDIA_API_KEY }}", txt, f"Missing NVIDIA_API_KEY in {wf}")
            self.assertNotIn("HF_TOKEN", txt, f"Forbidden HF_TOKEN found in {wf}")


class TestMissingAssetsQueue(unittest.TestCase):
    def test_enqueue_dedup_clear_and_telegram_alert(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            qpath = Path(td) / "missing_assets_queue.json"
            item1, is_new1 = maq.enqueue_missing_asset(
                mode="07",
                asset_type="sprite",
                name="boss_angry",
                target_path="assets/characters/boss_angry.png",
                style_prompt="2D chibi angry Thai boss transparent PNG",
                queue_path=qpath,
            )
            self.assertTrue(is_new1)
            self.assertEqual(item1["status"], "pending")
            self.assertEqual(item1["asset_type"], "sprite")

            # Duplicate by target_path must NOT add a second item
            item2, is_new2 = maq.enqueue_missing_asset(
                mode="07",
                asset_type="sprite",
                name="boss_angry",
                target_path="./assets//characters/boss_angry.png",
                style_prompt="2D chibi angry Thai boss transparent PNG (updated richer prompt)",
                queue_path=qpath,
            )
            self.assertFalse(is_new2)
            loaded = maq.load_queue(queue_path=qpath)
            self.assertEqual(len(loaded["items"]), 1)
            self.assertIn("updated richer prompt", loaded["items"][0]["style_prompt"])

            # Enqueue second distinct item (bgm)
            maq.enqueue_missing_asset(
                mode="12",
                asset_type="bgm",
                name="bgm_suspense",
                target_path="assets/bgm/suspense/",
                style_prompt="Royalty-free suspense instrumental",
                queue_path=qpath,
            )
            loaded2 = maq.load_queue(queue_path=qpath)
            self.assertEqual(len(loaded2["items"]), 2)

            # Telegram alert format must list items + exact 1-line Antigravity command
            msg = maq.format_telegram_missing_alert(loaded2["items"], mode="07")
            self.assertIn("assets/characters/boss_angry.png", msg)
            self.assertIn("assets/bgm/suspense/", msg)
            self.assertIn(
                "อ่าน config/missing_assets_queue.json แล้วเจนของที่ค้างทั้งหมด ล้างคิว แล้ว push ขึ้น main",
                msg,
            )

            # Verify Telegram #General notification calls shared_media_core.send_telegram_message
            with mock.patch.object(smc, "send_telegram_message", return_value=True) as m_send:
                sent = maq.notify_telegram_general(
                    loaded2["items"],
                    mode="07",
                    bot_token="fake_bot",
                    chat_id="-100999",
                    routes_json="{}",
                )
                self.assertTrue(sent)
                m_send.assert_called_once()
                self.assertIsNone(m_send.call_args.kwargs.get("message_thread_id"))

            # Clear specific item, then clear remaining
            removed1 = maq.clear_queue_items(["assets/characters/boss_angry.png"], queue_path=qpath)
            self.assertEqual(removed1, 1)
            self.assertEqual(len(maq.load_queue(queue_path=qpath)["items"]), 1)
            removed_all = maq.clear_queue_items(remove_all=True, queue_path=qpath)
            self.assertEqual(removed_all, 1)
            self.assertEqual(maq.load_queue(queue_path=qpath)["items"], [])

    def test_shared_select_bgm_for_mood_enqueues_missing_folder(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bgm_root = Path(td) / "bgm"
            (bgm_root / "dharma").mkdir(parents=True)
            fallback_mp3 = bgm_root / "dharma" / "fallback.mp3"
            fallback_mp3.write_bytes(b"ID3" + b"\x00" * 15000)
            qpath = Path(td) / "q.json"

            with (
                mock.patch.object(maq, "QUEUE_PATH", qpath),
                mock.patch.dict(os.environ, {"MISSING_ASSETS_SILENT": "true"}),
            ):
                picked = smc.select_bgm_for_mood("epic_battle", mode="07", bgm_root=bgm_root)
                self.assertEqual(picked, fallback_mp3)
                q = maq.load_queue(queue_path=qpath)
                self.assertEqual(len(q["items"]), 1)
                self.assertEqual(q["items"][0]["asset_type"], "bgm")
                self.assertEqual(q["items"][0]["target_path"], "assets/bgm/epic_battle/")

    def test_enqueue_skips_existing_files_on_disk_and_no_telegram_alert(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            qpath = Path(td) / "missing_assets_queue.json"
            # Existing Mode 07 sprites in repo MUST be skipped (no queue write, no Telegram alert)
            for name, rel in (
                ("friend_idle", "assets/sprites/m07/friend.png"),
                ("ton_idle", "assets/sprites/m07/ton.png"),
            ):
                item, is_new = maq.enqueue_missing_asset(
                    mode="07",
                    asset_type="sprite",
                    name=name,
                    target_path=rel,
                    style_prompt="2D sprite",
                    queue_path=qpath,
                )
                self.assertIsNone(item)
                self.assertFalse(is_new)

            self.assertEqual(maq.load_queue(queue_path=qpath)["items"], [])

            with (
                mock.patch.dict(os.environ, {"MISSING_ASSETS_SILENT": ""}, clear=False),
                mock.patch.object(maq, "notify_telegram_general") as m_tg,
            ):
                recorded = maq.record_and_notify_missing_assets(
                    [
                        {
                            "mode": "07",
                            "asset_type": "sprite",
                            "name": "friend_idle",
                            "target_path": "assets/sprites/m07/friend.png",
                            "style_prompt": "2D sprite",
                        },
                        {
                            "mode": "07",
                            "asset_type": "sprite",
                            "name": "ton_idle",
                            "target_path": "assets/sprites/m07/ton.png",
                            "style_prompt": "2D sprite",
                        },
                    ],
                    mode="07",
                    queue_path=qpath,
                    notify=True,
                )
                self.assertEqual(recorded, [])
                m_tg.assert_not_called()
                self.assertEqual(maq.load_queue(queue_path=qpath)["items"], [])


if __name__ == "__main__":
    unittest.main()
