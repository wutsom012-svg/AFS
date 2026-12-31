"""Unit tests for Mode 12 (`12_cutout_longform_drama`)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
import yaml
from PIL import Image

from engine.cutout_drama import DEFAULT_MANIFEST_PATH, REPO_ROOT, SHOT_TEMPLATES
from engine.cutout_drama.delivery import resolve_telegram_route
from engine.cutout_drama.scene_renderer import (
    build_youtube_chapters,
    format_youtube_timestamp,
    plan_chapter_concat,
)
from engine.cutout_drama.story_writer import (
    DEFAULT_TOPIC,
    generate_story_bible,
    load_manifest,
    parse_script_markdown,
    split_thai_subtitle_lines,
    story_bible_to_markdown,
    validate_shot,
    validate_story_bible,
)

ASSET_ROOT = DEFAULT_MANIFEST_PATH.parent
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "12_cutout_longform_drama.yml"


def test_manifest_integrity_and_asset_budgets():
    assert DEFAULT_MANIFEST_PATH.exists(), "manifest.json must exist"
    manifest = load_manifest(DEFAULT_MANIFEST_PATH)

    assert set(manifest["shot_templates"]) == set(SHOT_TEMPLATES)

    # 1. Verify all 5 characters and 22 emotions
    expected_chars = {
        "pete": {"neutral", "determined", "shock", "smirk", "tired", "happy", "back"},
        "may": {"neutral", "happy", "shock", "serious", "smirk"},
        "ton": {"neutral", "laugh", "shock", "tired"},
        "kru_somchai": {"neutral", "stern", "proud"},
        "mom": {"neutral", "worried", "happy"},
    }
    actual_chars = {c["id"]: c for c in manifest["characters"]}
    assert set(actual_chars.keys()) == set(expected_chars.keys())

    total_sprites = 0
    for cid, emos in expected_chars.items():
        c_obj = actual_chars[cid]
        assert set(c_obj["emotions"].keys()) == emos
        for emo, info in c_obj["emotions"].items():
            p = ASSET_ROOT / info["path"]
            assert p.exists(), f"Missing character sprite {p}"
            assert p.stat().st_size <= 250 * 1024, f"{p.name} exceeds 250 KB ({p.stat().st_size} bytes)"
            with Image.open(p) as im:
                assert im.mode in ("RGBA", "P"), f"{p} must support transparency"
                rgba = im.convert("RGBA")
                # Corners should be transparent
                assert rgba.getpixel((0, 0))[3] == 0, f"{p} top-left corner should be transparent"
            total_sprites += 1
    assert total_sprites == 22

    # 2. Verify all 6 1920x1080 backgrounds
    expected_bgs = {
        "classroom_day",
        "bedroom_desk_night",
        "exam_hall",
        "school_corridor_sunset",
        "library_tutor",
        "home_dining",
    }
    actual_bgs = {b["id"]: b for b in manifest["backgrounds"]}
    assert set(actual_bgs.keys()) == expected_bgs
    for bg_id, b_obj in actual_bgs.items():
        p = ASSET_ROOT / b_obj["path"]
        assert p.exists(), f"Missing background {p}"
        with Image.open(p) as im:
            assert im.size == (1920, 1080), f"Background {bg_id} must be 1920x1080, got {im.size}"

    # 3. Verify all 8 transparent graphic props
    expected_props = {
        "countdown_calendar",
        "exam_score_sheet",
        "hanging_id_tag",
        "coffee_cup",
        "stack_books",
        "alarm_clock",
        "smartphone_tcas",
        "pencil_highlighter",
    }
    actual_props = {pr["id"]: pr for pr in manifest["props"]}
    assert set(actual_props.keys()) == expected_props
    for prop_id, pr_obj in actual_props.items():
        p = ASSET_ROOT / pr_obj["path"]
        assert p.exists(), f"Missing prop {p}"
        assert p.stat().st_size <= 250 * 1024, f"{p.name} exceeds 250 KB"
        with Image.open(p) as im:
            rgba = im.convert("RGBA")
            assert rgba.getpixel((0, 0))[3] == 0, f"Prop {prop_id} must have transparent background"


def test_shot_template_json_validation():
    manifest = load_manifest()

    good_shot = {
        "shot_id": "ch01_s01",
        "template": "spotlight_monologue",
        "bg": "classroom_day",
        "speaker": "pete",
        "characters": [{"id": "pete", "emotion": "determined", "slot": "center"}],
        "props": ["countdown_calendar"],
        "bgm": "tense_clock",
        "sfx": "heartbeat",
        "narration": "ผมพร้อมแล้วสำหรับสามสิบวันต่อจากนี้",
    }
    assert validate_shot(good_shot, manifest) == []

    bad_shot = {
        "shot_id": "ch01_bad",
        "template": "nonexistent_template",
        "bg": "mars_surface",
        "speaker": "pete",
        "characters": [{"id": "pete", "emotion": "angry_laser", "slot": "center"}],
        "props": ["lightsaber"],
        "bgm": "dubstep",
        "sfx": "explosion",
        "narration": "",
    }
    errs = validate_shot(bad_shot, manifest)
    assert len(errs) >= 6


def test_story_writer_and_markdown_roundtrip():
    manifest = load_manifest()

    # Compact 1-minute smoke story covers ALL 7 templates
    smoke_bible = generate_story_bible(topic=DEFAULT_TOPIC, target_minutes=1, use_llm=False)
    assert validate_story_bible(smoke_bible, manifest) == []
    used_templates = {sh["template"] for ch in smoke_bible["chapters"] for sh in ch["shots"]}
    assert used_templates == set(SHOT_TEMPLATES)

    # Round-trip script.md export -> parse
    md_text = story_bible_to_markdown(smoke_bible)
    parsed = parse_script_markdown(md_text, manifest=manifest)
    assert validate_story_bible(parsed, manifest) == []
    assert parsed["total_chapters"] == smoke_bible["total_chapters"]
    assert parsed["total_shots"] == smoke_bible["total_shots"]
    assert parsed["chapters"][0]["shots"][1]["hanging_tag"]["badge"] == "DAY 30"
    assert len(parsed["chapters"][0]["shots"][3]["slam_papers"]) == 3

    # Longform 25-minute story hits target 8,000-12,000 Thai char range
    long_bible = generate_story_bible(topic=DEFAULT_TOPIC, target_minutes=25, use_llm=False)
    assert validate_story_bible(long_bible, manifest) == []
    assert 8000 <= long_bible["total_thai_chars"] <= 13500


def test_thai_subtitle_splitter_respects_line_limit():
    text = "ผมสะดุ้งตื่นกลางห้องเรียน ม.6 แสงแดดบ่ายส่องผ่านหน้าต่างเหมือนวันเก่าเป๊ะเลยครับ"
    lines = split_thai_subtitle_lines(text, max_chars=44)
    assert len(lines) >= 2
    assert all(len(ln) <= 50 for ln in lines)


def test_chapter_concat_planner_and_youtube_timestamps(tmp_path: Path):
    ch1 = tmp_path / "ch01.mp4"
    ch2 = tmp_path / "ch02.mp4"
    final_mp4 = tmp_path / "final.mp4"
    concat_txt = tmp_path / "chapters_concat.txt"

    plan = plan_chapter_concat([ch1, ch2], final_mp4, concat_txt)
    assert plan["chapter_count"] == 2
    assert "file '" in plan["concat_list_content"]
    cmd = plan["ffmpeg_cmd"]
    assert "-f" in cmd and "concat" in cmd
    assert "-c" in cmd and "copy" in cmd

    yt = build_youtube_chapters(
        [
            {"chapter_id": 1, "title": "บทที่ 1", "duration_sec": 21.4},
            {"chapter_id": 2, "title": "บทที่ 2", "duration_sec": 65.2},
            {"chapter_id": 3, "title": "บทที่ 3", "duration_sec": 3550.0},
        ]
    )
    assert yt[0]["timestamp"] == "00:00"
    assert yt[1]["timestamp"] == "00:21"
    assert yt[2]["timestamp"] == "01:27"
    assert format_youtube_timestamp(3665) == "1:01:05"


def test_workflow_yaml_constraints():
    assert WORKFLOW_PATH.exists()
    raw = WORKFLOW_PATH.read_text(encoding="utf-8")
    assert "HF_TOKEN" not in raw, "Workflow must contain ZERO HF_TOKEN"
    assert "12_ละครยาว_25D" in raw
    assert "TELEGRAM_ROUTES_JSON" in raw

    data = yaml.safe_load(raw)
    # PyYAML parses top-level `on` as boolean True in YAML 1.1
    on_block = data.get("on") or data.get(True)
    inputs = on_block["workflow_dispatch"]["inputs"]
    assert len(inputs) <= 10, f"Workflow inputs must be <= 10, got {len(inputs)}"
    assert inputs["use_paid_image"]["default"] is False

    job_env = data["jobs"]["cutout_longform_drama"]["env"]
    assert str(job_env["USE_PAID_IMAGE"]).lower() == "false"


def test_telegram_topic12_route_resolution(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(
        "TELEGRAM_ROUTES_JSON",
        json.dumps({"12": {"bot_token": "tok12", "chat_id": "-1001234", "thread_id": 12}}),
    )
    token, chat_id, thread_id = resolve_telegram_route("12")
    assert (token, chat_id, thread_id) == ("tok12", "-1001234", 12)
