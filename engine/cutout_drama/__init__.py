"""Mode 12 — 2.5D Paper-Cutout Long-form 16:9 Thai Storytelling Drama Engine."""

from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parent
REPO_ROOT = ENGINE_DIR.parent.parent
DEFAULT_MANIFEST_PATH = REPO_ROOT / "assets" / "cutout_drama" / "manifest.json"

SHOT_TEMPLATES = (
    "spotlight_monologue",
    "eyelid_wakeup",
    "paper_slam_montage",
    "hanging_profile_card",
    "two_shot_dialogue",
    "group_classroom_pan",
    "prop_closeup",
)

BGM_MOODS = (
    "warm_nostalgic",
    "tense_clock",
    "study_focus",
    "emotional_piano",
    "triumph",
    "dharma_calm",
    "mystery_history",
    "drama_tense",
    "comedy_light",
    "boss_theme",
)

SFX_CUES = (
    "none",
    "fanfare_ta_da",
    "record_scratch",
    "dun_dun",
    "sparkle_ding",
    "pop_boing",
    "crickets",
    "whoosh_in",
    "gasp_hit",
    "whoosh",
    "pop",
    "paper_slam",
    "clock_tick",
    "pen_write",
    "school_bell",
    "tag_slide",
    "heartbeat",
    "temple_bell",
    "page_turn",
    "dramatic_hit",
)
