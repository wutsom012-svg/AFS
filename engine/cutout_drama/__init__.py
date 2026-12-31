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
)

SFX_CUES = (
    "none",
    "paper_slam",
    "clock_tick",
    "pen_write",
    "school_bell",
    "tag_slide",
    "heartbeat",
)
