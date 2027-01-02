"""Mode 12 — 2.5D Paper-Cutout Long-form 16:9 Thai Storytelling Drama Engine."""

from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parent
REPO_ROOT = ENGINE_DIR.parent.parent
DEFAULT_MANIFEST_PATH = REPO_ROOT / "assets" / "cutout_drama" / "manifest.json"

LHOPLAY_SHOT_PRESETS = (
    "two_shot_punch",
    "wide_pan_ltr",
    "wide_pan_rtl",
    "pull_out_reveal",
    "flux_insert",
    "prop_badge_side",
    "motion_stat_card",
    "silhouette_mystery",
)

SHOT_TEMPLATES = (
    "spotlight_monologue",
    "eyelid_wakeup",
    "paper_slam_montage",
    "hanging_profile_card",
    "two_shot_dialogue",
    "group_classroom_pan",
    "prop_closeup",
)

ALL_SHOT_TEMPLATES = SHOT_TEMPLATES + LHOPLAY_SHOT_PRESETS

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
    "news_broadcast",
    "grand_documentary",
    "comedy_quirky",
    "tension_light",
    "busy_street",
    "warm_acoustic",
    "negotiation_pulse",
    "upbeat_hustle",
    "cliffhanger_sting",
    "emotional_triumph",
    "corporate_epic",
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
    "news_intro_chime",
    "camera_shutter",
    "phone_ping",
    "shop_bell",
    "page_flip",
    "pen_sign",
    "cash_register",
    "footsteps",
    "slam_impact",
)
