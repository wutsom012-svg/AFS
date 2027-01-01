# === V7.0 Paid-First Gemini Key Injector ===
def _v7_apply_paid_first_keys():
    import os
    paid = (os.environ.get("DHARMA_LLM_KEY") or "").strip()
    prio = str(os.environ.get("KEY_PRIORITY", "FREE_ONLY")).strip().upper()
    allow_paid = (prio == "PAID_FIRST") or (str(os.environ.get("ALLOW_PAID_KEY", "false")).strip().lower() in ("1", "true", "yes"))
    existing = [k.strip() for k in (os.environ.get("GEMINI_API_KEYS") or "").replace("\n", ",").split(",") if k.strip() and k.strip() != paid]
    if allow_paid and paid:
        ordered = ([paid] + existing) if prio == "PAID_FIRST" else (existing + [paid])
        os.environ["GEMINI_API_KEYS"] = ",".join(ordered)
        print(f"💳 [Paid Opt-In] ใช้โหมด {prio} (ฟรี {len(existing)} + Paid ...{paid[-4:]})", flush=True)
    else:
        os.environ["GEMINI_API_KEYS"] = ",".join(existing)
        if os.environ.get("GEMINI_API_KEY", "").strip() == paid and paid:
            os.environ["GEMINI_API_KEY"] = existing[0] if existing else ""
        print(f"🆓 [V8.6 STRICT FREE-ONLY] ใช้เฉพาะคีย์ฟรี {len(existing)} คีย์ (ล็อกบล็อกคีย์ Paid 100% — 0 บาท!)", flush=True)

_v7_apply_paid_first_keys()
# ===========================================

import base64
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

RAW_KEYS = os.getenv("GEMINI_API_KEYS", "").strip()
MODEL_NAME = os.getenv("GEMINI_MODEL", "gemini-4-helium").strip()
PHYSICS_PROMPT = str(os.getenv("PHYSICS_PROMPT", "") or "").strip()
GAME_STYLE = str(os.getenv("GAME_STYLE", "RANDOM_VIRAL") or "RANDOM_VIRAL").strip()
GAME_MODE = str(os.getenv("GAME_MODE", "random") or "random").strip().lower()
DURATION_SEC = max(15, min(60, int(str(os.getenv("DURATION_SEC", "30") or "30").strip())))
ASPECT_RATIO = str(os.getenv("ASPECT_RATIO", "9:16") or "9:16").strip()

ARCADE_GAME_MODES = (
    "exp_wall_race",
    "ring_escape",
    "growing_ball_duel",
)
ARCADE_ENGINE_DIR = _SCRIPTS_DIR.parent / "engine" / "physics_arcade"

FPS = max(30, min(60, int(str(os.getenv("PHYSICS_FPS", "60") or "60").strip())))
SR = 44100
W, H = (1280, 720) if "16:9" in ASPECT_RATIO else (1080, 1920)

THAI_CHAR_RE = re.compile(r"[\u0E00-\u0E7F]+")

# C-Major Pentatonic across 3 lush octaves for warm marimba/kalimba & piano chords
PENTATONIC_SCALE_HZ = (
    261.63, 293.66, 329.63, 392.00, 440.00,
    523.25, 587.33, 659.25, 783.99, 880.00,
    1046.50, 1174.66, 1318.51,
)

STUDIO_PALETTES = {
    "cyber_cyan": {
        "bg0": "#122147",
        "bg1": "#0a1128",
        "bg2": "#040610",
        "grid": "rgba(56, 189, 248, 0.08)",
        "wall": "#38bdf8",
        "wall2": "#a78bfa",
        "pillBg": "rgba(12, 20, 44, 0.80)",
        "pillBorder": "rgba(56, 189, 248, 0.58)",
        "accent": "#22d3ee",
        "gold": "#fbbf24",
        "balls": ["#22d3ee", "#818cf8", "#f472b6", "#34d399", "#fbbf24"],
        "slots": [
            {"label": "x2", "mult": 2, "color": "#38bdf8"},
            {"label": "x3", "mult": 3, "color": "#a78bfa"},
            {"label": "x10", "mult": 10, "color": "#fbbf24"},
            {"label": "x5", "mult": 5, "color": "#f472b6"},
            {"label": "x2", "mult": 2, "color": "#34d399"},
        ],
    },
    "aurora_violet": {
        "bg0": "#221549",
        "bg1": "#110a2a",
        "bg2": "#05040f",
        "grid": "rgba(167, 139, 250, 0.09)",
        "wall": "#a78bfa",
        "wall2": "#f472b6",
        "pillBg": "rgba(20, 14, 46, 0.80)",
        "pillBorder": "rgba(192, 132, 252, 0.62)",
        "accent": "#c084fc",
        "gold": "#fde047",
        "balls": ["#c084fc", "#f472b6", "#38bdf8", "#fb7185", "#fde047"],
        "slots": [
            {"label": "x2", "mult": 2, "color": "#818cf8"},
            {"label": "x3", "mult": 3, "color": "#38bdf8"},
            {"label": "x10", "mult": 10, "color": "#fde047"},
            {"label": "x5", "mult": 5, "color": "#f472b6"},
            {"label": "x2", "mult": 2, "color": "#2dd4bf"},
        ],
    },
    "solar_gold": {
        "bg0": "#2b1d12",
        "bg1": "#140f1c",
        "bg2": "#06050b",
        "grid": "rgba(251, 191, 36, 0.08)",
        "wall": "#fbbf24",
        "wall2": "#fb7185",
        "pillBg": "rgba(24, 18, 28, 0.82)",
        "pillBorder": "rgba(251, 191, 36, 0.60)",
        "accent": "#fbbf24",
        "gold": "#fef08a",
        "balls": ["#fbbf24", "#fb923c", "#f43f5e", "#38bdf8", "#4ade80"],
        "slots": [
            {"label": "x2", "mult": 2, "color": "#38bdf8"},
            {"label": "x3", "mult": 3, "color": "#fb923c"},
            {"label": "x10", "mult": 10, "color": "#fef08a"},
            {"label": "x5", "mult": 5, "color": "#f43f5e"},
            {"label": "x2", "mult": 2, "color": "#4ade80"},
        ],
    },
    "emerald_neon": {
        "bg0": "#0b2b2b",
        "bg1": "#081722",
        "bg2": "#03080e",
        "grid": "rgba(52, 211, 153, 0.08)",
        "wall": "#34d399",
        "wall2": "#22d3ee",
        "pillBg": "rgba(8, 26, 30, 0.82)",
        "pillBorder": "rgba(52, 211, 153, 0.60)",
        "accent": "#34d399",
        "gold": "#facc15",
        "balls": ["#34d399", "#22d3ee", "#a3e635", "#60a5fa", "#facc15"],
        "slots": [
            {"label": "x2", "mult": 2, "color": "#22d3ee"},
            {"label": "x3", "mult": 3, "color": "#60a5fa"},
            {"label": "x10", "mult": 10, "color": "#facc15"},
            {"label": "x5", "mult": 5, "color": "#34d399"},
            {"label": "x2", "mult": 2, "color": "#a3e635"},
        ],
    },
}

STUDIO_PRESETS = {
    "MULTIPLY_DROP": [
        {
            "game_title": "Neon Plinko Multiplier Cascade",
            "hook_title": "Wait For 400 Balls...",
            "caption": "Every x10 tray drop multiplies the neon storm. Sound ON for marimba ASMR!\n#oddlysatisfying #physics #asmr #simulation #shorts",
            "palette": "cyber_cyan",
        },
        {
            "game_title": "Which Multiplier Wins",
            "hook_title": "Which Multiplier Wins?",
            "caption": "Watch the neon cascade chase the center x10 slot. Wait for the climax!\n#oddlysatisfying #physics #asmr #simulation #shorts",
            "palette": "aurora_violet",
        },
        {
            "game_title": "Golden Cascade Physics Drop",
            "hook_title": "Can It Hit x10 Again?",
            "caption": "Soft pentatonic chimes on every single peg bounce. Pure physics ASMR.\n#oddlysatisfying #physics #asmr #simulation #shorts",
            "palette": "solar_gold",
        },
        {
            "game_title": "Emerald Neon Ball Cascade",
            "hook_title": "1 Ball To 400+ Drops",
            "caption": "Satisfying neon peg physics with zero clutter and smooth 60fps flow.\n#oddlysatisfying #physics #asmr #simulation #shorts",
            "palette": "emerald_neon",
        },
    ],
    "BOUNCING_RING": [
        {
            "game_title": "Neon 8-Ring Escape Simulation",
            "hook_title": "Can It Escape 8 Rings?",
            "caption": "Every bounce plays a warm pentatonic note until all 8 neon rings shatter!\n#oddlysatisfying #physics #asmr #simulation #shorts",
            "palette": "cyber_cyan",
        },
        {
            "game_title": "Aurora Ring Breaker ASMR",
            "hook_title": "Wait For The Final Ring",
            "caption": "Hypnotic spinning rings with glowing motion trails and crystal chimes.\n#oddlysatisfying #physics #asmr #simulation #shorts",
            "palette": "aurora_violet",
        },
    ],
    "BATTLE_ARENA": [
        {
            "game_title": "Cyan vs Magenta Physics Clash",
            "hook_title": "Cyan vs Magenta Clash",
            "caption": "Who survives the neon arena? Turn sound ON for satisfying impact chimes!\n#oddlysatisfying #physics #asmr #simulation #shorts",
            "palette": "cyber_cyan",
        },
    ],
}

# Shared compact studio helpers injected into every template JS
_STUDIO_COMMON_JS = r"""
const _NOTES = [261.63, 293.66, 329.63, 392.00, 440.00, 523.25, 587.33, 659.25, 783.99, 880.00, 1046.50, 1174.66, 1318.51];
const _FONT_STACK = '"Liberation Sans", "DejaVu Sans", Arial, sans-serif';
let _rngState = 1;
function _rand() {
  _rngState = (_rngState * 1664525 + 1013904223) >>> 0;
  return _rngState / 4294967296;
}
function _clamp(v, lo, hi) { return v < lo ? lo : (v > hi ? hi : v); }
function _roundRectPath(ctx, x, y, w, h, r) {
  const rad = Math.max(0, Math.min(r, w * 0.5, h * 0.5));
  ctx.beginPath();
  ctx.moveTo(x + rad, y);
  ctx.arcTo(x + w, y, x + w, y + h, rad);
  ctx.arcTo(x + w, y + h, x, y + h, rad);
  ctx.arcTo(x, y + h, x, y, rad);
  ctx.arcTo(x, y, x + w, y, rad);
  ctx.closePath();
}
function _hexToRgba(hex, alpha) {
  const h = String(hex || "#38bdf8").replace("#", "");
  const v = h.length === 3 ? h.split("").map(c => c + c).join("") : h;
  const r = parseInt(v.slice(0, 2), 16) || 56;
  const g = parseInt(v.slice(2, 4), 16) || 189;
  const b = parseInt(v.slice(4, 6), 16) || 248;
  return `rgba(${r},${g},${b},${alpha})`;
}
function _makeBallSprite(color, r) {
  const pad = Math.ceil(r * 1.9);
  const sz = (r + pad) * 2;
  const cv = document.createElement("canvas");
  cv.width = sz; cv.height = sz;
  const g = cv.getContext("2d");
  const c = sz * 0.5;
  const bloom = g.createRadialGradient(c, c, r * 0.15, c, c, r + pad);
  bloom.addColorStop(0.0, _hexToRgba(color, 0.85));
  bloom.addColorStop(0.32, _hexToRgba(color, 0.42));
  bloom.addColorStop(0.66, _hexToRgba(color, 0.12));
  bloom.addColorStop(1.0, _hexToRgba(color, 0.0));
  g.fillStyle = bloom;
  g.beginPath(); g.arc(c, c, r + pad, 0, Math.PI * 2); g.fill();
  const body = g.createRadialGradient(c - r * 0.32, c - r * 0.34, r * 0.08, c, c, r);
  body.addColorStop(0.0, "#ffffff");
  body.addColorStop(0.38, color);
  body.addColorStop(1.0, _hexToRgba(color, 0.88));
  g.fillStyle = body;
  g.beginPath(); g.arc(c, c, r, 0, Math.PI * 2); g.fill();
  g.strokeStyle = "rgba(255,255,255,0.68)";
  g.lineWidth = Math.max(1.2, r * 0.1);
  g.stroke();
  return { cv, half: c };
}
function _makePegSprite(color, r, flash) {
  const pad = Math.ceil(r * (flash ? 3.2 : 2.1));
  const sz = (r + pad) * 2;
  const cv = document.createElement("canvas");
  cv.width = sz; cv.height = sz;
  const g = cv.getContext("2d");
  const c = sz * 0.5;
  const glow = g.createRadialGradient(c, c, r * 0.2, c, c, r + pad);
  glow.addColorStop(0.0, flash ? "rgba(255,255,255,0.95)" : _hexToRgba(color, 0.55));
  glow.addColorStop(0.45, _hexToRgba(color, flash ? 0.52 : 0.20));
  glow.addColorStop(1.0, _hexToRgba(color, 0.0));
  g.fillStyle = glow;
  g.beginPath(); g.arc(c, c, r + pad, 0, Math.PI * 2); g.fill();
  g.fillStyle = flash ? "#ffffff" : "#d8e9ff";
  g.beginPath(); g.arc(c, c, r, 0, Math.PI * 2); g.fill();
  g.strokeStyle = flash ? "#ffffff" : color;
  g.lineWidth = Math.max(2, r * 0.28);
  g.stroke();
  return { cv, half: c };
}
function _drawGlassPill(ctx, x, y, w, h, radius, fillBg, borderCol, accentCol, glowAlpha) {
  ctx.save();
  _roundRectPath(ctx, x, y, w, h, radius);
  const gr = ctx.createLinearGradient(x, y, x, y + h);
  gr.addColorStop(0, "rgba(30, 41, 78, 0.84)");
  gr.addColorStop(1, fillBg);
  ctx.fillStyle = gr;
  ctx.fill();
  if (glowAlpha > 0) {
    ctx.strokeStyle = _hexToRgba(accentCol, glowAlpha);
    ctx.lineWidth = Math.max(4, h * 0.12);
    ctx.stroke();
  }
  ctx.strokeStyle = borderCol;
  ctx.lineWidth = Math.max(2, h * 0.032);
  ctx.stroke();
  // Specular top glass highlight line
  ctx.beginPath();
  ctx.moveTo(x + radius, y + Math.max(2.5, h * 0.055));
  ctx.lineTo(x + w - radius, y + Math.max(2.5, h * 0.055));
  ctx.strokeStyle = "rgba(255, 255, 255, 0.36)";
  ctx.lineWidth = Math.max(1.5, h * 0.024);
  ctx.stroke();
  ctx.restore();
}
function _drawHudHeader(ctx, W, H, scale, pal, hookText, leftLabel, leftVal, rightLabel, rightVal, scoreFlash) {
  const pillW = Math.min(W * 0.88, W - 48 * scale);
  const pillX = (W - pillW) * 0.5;
  const pillY = Math.round(H * 0.042);
  const pillH = Math.round(H * 0.068);
  _drawGlassPill(ctx, pillX, pillY, pillW, pillH, pillH * 0.48, pal.pillBg, pal.pillBorder, pal.wall, 0.18);

  ctx.save();
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.font = `800 ${Math.round(35 * scale)}px ${_FONT_STACK}`;
  ctx.fillStyle = "#f8fafc";
  ctx.fillText(hookText, W * 0.5, pillY + pillH * 0.52, pillW * 0.90);

  const statY = pillY + pillH + Math.round(H * 0.016);
  const statH = Math.round(H * 0.046);
  const gap = Math.round(16 * scale);
  const statW = Math.round((pillW - gap) * 0.5);

  _drawGlassPill(ctx, pillX, statY, statW, statH, statH * 0.48, pal.pillBg, _hexToRgba(pal.wall, 0.62), pal.wall, 0.10);
  const dotR = Math.max(5, Math.round(5.5 * scale));
  ctx.fillStyle = pal.accent;
  ctx.beginPath(); ctx.arc(pillX + Math.round(24 * scale), statY + statH * 0.5, dotR, 0, Math.PI * 2); ctx.fill();
  ctx.font = `800 ${Math.round(21 * scale)}px ${_FONT_STACK}`;
  ctx.fillStyle = "#e2e8f0";
  ctx.fillText(`${leftLabel}: ${leftVal}`, pillX + statW * 0.53, statY + statH * 0.52, statW * 0.78);

  const rx = pillX + statW + gap;
  const rBorder = scoreFlash > 0.1 ? _hexToRgba("#fef08a", 0.95) : _hexToRgba(pal.gold, 0.65);
  _drawGlassPill(ctx, rx, statY, statW, statH, statH * 0.48, pal.pillBg, rBorder, pal.gold, scoreFlash > 0.1 ? 0.30 : 0.10);
  ctx.fillStyle = pal.gold;
  ctx.beginPath(); ctx.arc(rx + Math.round(24 * scale), statY + statH * 0.5, dotR, 0, Math.PI * 2); ctx.fill();
  ctx.fillStyle = scoreFlash > 0.1 ? "#fef08a" : "#f8fafc";
  ctx.fillText(`${rightLabel}: ${rightVal}`, rx + statW * 0.53, statY + statH * 0.52, statW * 0.78);
  ctx.restore();
}
function _buildStudioBackground(W, H, scale, pal, wallL, wallR, ceilY, floorY) {
  const cv = document.createElement("canvas");
  cv.width = W; cv.height = H;
  const g = cv.getContext("2d");

  const rad = g.createRadialGradient(W * 0.5, (ceilY + floorY) * 0.46, 30 * scale, W * 0.5, H * 0.5, Math.max(W, H) * 0.78);
  rad.addColorStop(0.0, pal.bg0);
  rad.addColorStop(0.55, pal.bg1);
  rad.addColorStop(1.0, pal.bg2);
  g.fillStyle = rad;
  g.fillRect(0, 0, W, H);

  // Subtle ambient vignette glows near left/right rails
  const gL = g.createRadialGradient(wallL, (ceilY + floorY) * 0.5, 4, wallL, (ceilY + floorY) * 0.5, 220 * scale);
  gL.addColorStop(0, _hexToRgba(pal.wall, 0.14)); gL.addColorStop(1, "rgba(0,0,0,0)");
  g.fillStyle = gL; g.fillRect(0, 0, W, H);
  const gR = g.createRadialGradient(wallR, (ceilY + floorY) * 0.5, 4, wallR, (ceilY + floorY) * 0.5, 220 * scale);
  gR.addColorStop(0, _hexToRgba(pal.wall2, 0.14)); gR.addColorStop(1, "rgba(0,0,0,0)");
  g.fillStyle = gR; g.fillRect(0, 0, W, H);

  // Subtle architectural grid strictly inside playfield
  const gridStep = Math.max(36, Math.round(44 * scale));
  g.save();
  g.beginPath();
  g.rect(wallL, ceilY, wallR - wallL, floorY - ceilY);
  g.clip();
  g.strokeStyle = pal.grid;
  g.lineWidth = Math.max(1, scale * 0.9);
  for (let gx = wallL; gx <= wallR; gx += gridStep) {
    g.beginPath(); g.moveTo(gx, ceilY); g.lineTo(gx, floorY); g.stroke();
  }
  for (let gy = ceilY; gy <= floorY; gy += gridStep) {
    g.beginPath(); g.moveTo(wallL, gy); g.lineTo(wallR, gy); g.stroke();
  }
  // Tiny subtle studio dots at intersections
  g.fillStyle = _hexToRgba(pal.wall, 0.13);
  for (let gx = wallL + gridStep; gx < wallR; gx += gridStep * 2) {
    for (let gy = ceilY + gridStep; gy < floorY; gy += gridStep * 2) {
      g.fillRect(gx - 1.5, gy - 1.5, 3, 3);
    }
  }
  g.restore();

  // Outer glowing neon arena containment frame (ceiling rail + left/right walls + bottom deck)
  const radBox = Math.round(20 * scale);
  g.save();
  _roundRectPath(g, wallL, ceilY, wallR - wallL, floorY - ceilY, radBox);
  const frameGrad = g.createLinearGradient(wallL, ceilY, wallR, floorY);
  frameGrad.addColorStop(0, pal.wall);
  frameGrad.addColorStop(0.5, pal.wall2);
  frameGrad.addColorStop(1, pal.wall);
  g.strokeStyle = _hexToRgba(pal.wall, 0.20);
  g.lineWidth = Math.round(12 * scale);
  g.stroke();
  g.strokeStyle = frameGrad;
  g.lineWidth = Math.max(3, Math.round(3.2 * scale));
  g.stroke();
  g.restore();

  // Top ceiling energy rail divider below HUD
  g.save();
  const railGrad = g.createLinearGradient(wallL, ceilY, wallR, ceilY);
  railGrad.addColorStop(0, _hexToRgba(pal.wall, 0.0));
  railGrad.addColorStop(0.5, "rgba(255,255,255,0.55)");
  railGrad.addColorStop(1, _hexToRgba(pal.wall2, 0.0));
  g.strokeStyle = railGrad;
  g.lineWidth = Math.max(2, Math.round(2 * scale));
  g.beginPath(); g.moveTo(wallL + 24 * scale, ceilY + 1); g.lineTo(wallR - 24 * scale, ceilY + 1); g.stroke();
  g.restore();

  return cv;
}
"""

STUDIO_PLINKO_JS = (
    _STUDIO_COMMON_JS
    + r"""
const _PAL = __STUDIO_PALETTE_JSON__;
let _W, _H, _scale, _dur, _hook;
let _hudBottom, _ceilY, _floorY, _wallL, _wallR, _slotH, _slotTop, _slotTriggerY, _slotW, _divW;
let _ballR, _pegR, _maxSpeed, _maxActive;
let _bgCv, _ballSprites, _pegSprites, _pegFlashSprites;
let _pegs, _slots, _balls, _sparks, _rings, _popups;
let _totalBalls, _score, _slotHits, _spawnQueue, _spawnTimer, _nozzleX, _nozzleDir;
let _gateX, _gateY, _gateW, _gateH, _gatePhase;
let _scoreFlash, _shake, _noteIdx, _lastSlotSfxT, _lastPegSfxT;
let _hudViolations, _wallViolations, _floorViolations, _maxSpeedObserved, _maxActiveObserved;
let _ambientTicks;

window.initGame = function(W, H, SEED, DURATION, HOOK_TITLE) {
  _W = W; _H = H; _dur = Math.max(10, Number(DURATION) || 30);
  _scale = Math.min(W, H) / 720.0;
  _rngState = (SEED >>> 0) || 424242;
  _hook = String(HOOK_TITLE || "Wait For 400 Balls...").trim();

  _hudBottom = Math.round(H * 0.195);
  _ceilY = Math.round(H * 0.215);
  _wallL = Math.round(W * 0.055);
  _wallR = Math.round(W * 0.945);
  _floorY = Math.round(H * 0.875);
  _slotH = Math.min(Math.round(138 * _scale), Math.round((_floorY - _ceilY) * 0.22));
  _slotTop = _floorY - _slotH;
  _slotTriggerY = _slotTop + Math.round(_slotH * 0.34);

  const arenaW = _wallR - _wallL;
  _ballR = Math.max(8, Math.round(10.8 * _scale));
  _pegR = Math.max(5, Math.round(6.6 * _scale));
  _maxSpeed = 940 * _scale;
  _maxActive = 72;
  _divW = Math.max(6, Math.round(7.5 * _scale));

  _bgCv = _buildStudioBackground(_W, _H, _scale, _PAL, _wallL, _wallR, _ceilY, _floorY);
  _ballSprites = _PAL.balls.map(c => _makeBallSprite(c, _ballR));
  _pegSprites = _PAL.balls.map(c => _makePegSprite(c, _pegR, false));
  _pegFlashSprites = _PAL.balls.map(c => _makePegSprite(c, Math.round(_pegR * 1.28), true));

  // Build 5 physical bottom multiplier trays with vertical divider walls
  const slotDefs = _PAL.slots || [
    { label: "x2", mult: 2, color: "#38bdf8" },
    { label: "x3", mult: 3, color: "#a78bfa" },
    { label: "x10", mult: 10, color: "#fbbf24" },
    { label: "x5", mult: 5, color: "#f472b6" },
    { label: "x2", mult: 2, color: "#34d399" }
  ];
  _slotW = arenaW / slotDefs.length;
  _slots = slotDefs.map((sd, idx) => ({
    idx, label: sd.label, mult: sd.mult, color: sd.color,
    x0: _wallL + idx * _slotW, x1: _wallL + (idx + 1) * _slotW,
    cx: _wallL + (idx + 0.5) * _slotW, flash: 0, hits: 0
  }));

  // 9 staggered neon peg rows with generous clearance (> 5.2 * ballR) so balls never jam
  _pegs = [];
  const rows = 9;
  const pegTopY = _ceilY + Math.round((_slotTop - _ceilY) * 0.14);
  const pegBotY = _slotTop - Math.round(Math.max(58 * _scale, (_slotTop - _ceilY) * 0.11));
  const rowStep = (pegBotY - pegTopY) / (rows - 1);
  const maxCols = 9;
  const sideMargin = Math.max(_ballR * 3.1, 44 * _scale);
  const colStep = (arenaW - sideMargin * 2) / (maxCols - 1);

  for (let r = 0; r < rows; r++) {
    const isOdd = r % 2 === 1;
    const cols = isOdd ? maxCols - 1 : maxCols;
    const rowW = (cols - 1) * colStep;
    const startX = (_wallL + _wallR - rowW) * 0.5;
    const py = pegTopY + r * rowStep;
    for (let c = 0; c < cols; c++) {
      _pegs.push({
        x: startX + c * colStep,
        y: py,
        r: _pegR,
        colIdx: (r + c) % _PAL.balls.length,
        flash: 0,
        pulse: 0
      });
    }
  }

  // Oscillating holographic x2 split gate inside upper-mid arena
  _gateW = Math.round(arenaW * 0.17);
  _gateH = Math.max(12, Math.round(16 * _scale));
  _gateY = pegTopY + Math.round(rowStep * 3.5);
  _gateX = (_wallL + _wallR) * 0.5;
  _gatePhase = 0;

  _balls = []; _sparks = []; _rings = []; _popups = [];
  _totalBalls = 0; _score = 0; _slotHits = 0;
  _spawnQueue = 6; _spawnTimer = 0.0;
  _nozzleX = (_wallL + _wallR) * 0.5; _nozzleDir = 1;
  _scoreFlash = 0; _shake = 0; _noteIdx = 0;
  _lastSlotSfxT = -1; _lastPegSfxT = -1;
  _hudViolations = 0; _wallViolations = 0; _floorViolations = 0;
  _maxSpeedObserved = 0; _maxActiveObserved = 0;
  _ambientTicks = [];

  // Seed 4 balls right below ceiling nozzle so frame 0 is immediately vibrant
  for (let k = 0; k < 4; k++) {
    _spawnBall(_nozzleX + (k - 1.5) * 34 * _scale, _ceilY + _ballR + 14 * _scale, (k - 1.5) * 58 * _scale, 40 * _scale);
  }
};

function _spawnBall(x, y, vx, vy) {
  if (_balls.length >= _maxActive) return false;
  const cx = _clamp(x, _wallL + _ballR + 2, _wallR - _ballR - 2);
  const cy = _clamp(y, _ceilY + _ballR + 2, _slotTop - _ballR - 4);
  const colIdx = _totalBalls % _PAL.balls.length;
  _totalBalls++;
  _balls.push({
    x: cx, y: cy, vx, vy, r: _ballR, colIdx,
    trail: [{ x: cx, y: cy }],
    age: 0, stuckT: 0, gateCd: 0, alive: true
  });
  if (_balls.length > _maxActiveObserved) _maxActiveObserved = _balls.length;
  return true;
}

window.stepAndDraw = function(ctx, t, dt, frameIdx, sfx) {
  const safeDt = Math.min(0.05, Math.max(0.001, dt));
  const sub = 6;
  const sdt = safeDt / sub;
  const gravity = 820 * _scale;
  const restPeg = 0.64;
  const restWall = 0.65;
  const restCeil = 0.58;
  const restBall = 0.60;
  const minX = _wallL + _ballR;
  const maxX = _wallR - _ballR;
  const minY = _ceilY + _ballR;
  const maxY = _floorY - _ballR;

  // Escalate nozzle speed & drop rate cleanly toward finale (hits ~380-480 total balls in 30s)
  const prog = _clamp(t / _dur, 0, 1);
  const baseDropInterval = Math.max(0.065, 0.28 - prog * 0.20);
  _spawnTimer -= safeDt;
  if (_spawnTimer <= 0 && _balls.length < _maxActive) {
    _spawnTimer = baseDropInterval;
    const burst = prog > 0.72 ? 2 : (prog > 0.35 && _spawnQueue > 2 ? 2 : 1);
    for (let bi = 0; bi < burst; bi++) {
      if (_balls.length >= _maxActive) break;
      const spread = (_rand() - 0.5) * 44 * _scale;
      const vx = (_rand() - 0.5) * 190 * _scale;
      _spawnBall(_nozzleX + spread, _ceilY + _ballR + 12 * _scale, vx, 75 * _scale);
      if (_spawnQueue > 0) _spawnQueue--;
    }
  }

  for (let s = 0; s < sub; s++) {
    // Oscillate top nozzle and holographic x2 gate smoothly
    const nozMin = _wallL + (_wallR - _wallL) * 0.16;
    const nozMax = _wallR - (_wallR - _wallL) * 0.16;
    _nozzleX += _nozzleDir * (145 + 65 * prog) * _scale * sdt;
    if (_nozzleX > nozMax) { _nozzleX = nozMax; _nozzleDir = -1; }
    else if (_nozzleX < nozMin) { _nozzleX = nozMin; _nozzleDir = 1; }

    _gatePhase += sdt * (1.25 + 0.35 * prog);
    const gateSpan = (_wallR - _wallL - _gateW - 90 * _scale) * 0.48;
    _gateX = (_wallL + _wallR) * 0.5 + Math.sin(_gatePhase) * gateSpan;

    // 1. Integrate + wall/ceiling/peg/divider/gate collisions
    for (let i = 0; i < _balls.length; i++) {
      const b = _balls[i];
      if (!b.alive) continue;
      b.age += sdt;
      if (b.gateCd > 0) b.gateCd -= sdt;

      b.vy += gravity * sdt;
      b.vx *= Math.pow(0.996, sdt * 60);
      b.x += b.vx * sdt;
      b.y += b.vy * sdt;

      // Left/Right Neon Walls
      if (b.x < minX) {
        b.x = minX;
        b.vx = Math.abs(b.vx) * restWall;
      } else if (b.x > maxX) {
        b.x = maxX;
        b.vx = -Math.abs(b.vx) * restWall;
      }
      // Hard Ceiling below HUD (never enters top text zone!)
      if (b.y < minY) {
        b.y = minY;
        b.vy = Math.abs(b.vy) * restCeil;
      }

      // Holographic x2 split gate (mid-board)
      if (b.gateCd <= 0 && b.y >= _gateY - _gateH * 0.5 - b.r && b.y <= _gateY + _gateH * 0.5 + b.r &&
          Math.abs(b.x - _gateX) <= _gateW * 0.5) {
        b.gateCd = 0.85;
        if (_balls.length < _maxActive - 4) {
          _spawnBall(b.x + 12 * _scale, b.y + 8 * _scale, Math.abs(b.vx) * 0.7 + 90 * _scale, Math.max(120 * _scale, b.vy * 0.85));
          b.vx = -Math.abs(b.vx) * 0.7 - 90 * _scale;
          _rings.push({ x: b.x, y: _gateY, r: 8 * _scale, maxR: 48 * _scale, col: _PAL.gold, life: 1 });
          if (t - _lastPegSfxT > 0.055) {
            sfx.note(_NOTES[(_noteIdx + 4) % _NOTES.length], 0.24, 0.20, b.x / _W);
            _lastPegSfxT = t;
          }
        }
      }

      // Peg collisions (with flash, scale pulse, impact ring, sparks, pentatonic chime)
      for (let pIdx = 0; pIdx < _pegs.length; pIdx++) {
        const pg = _pegs[pIdx];
        const dx = b.x - pg.x;
        const dy = b.y - pg.y;
        const minDist = b.r + pg.r;
        const d2 = dx * dx + dy * dy;
        if (d2 < minDist * minDist && d2 > 1e-6) {
          const d = Math.sqrt(d2);
          const nx = dx / d;
          const ny = dy / d;
          b.x = pg.x + nx * (minDist + 0.4);
          b.y = pg.y + ny * (minDist + 0.4);
          const vn = b.vx * nx + b.vy * ny;
          if (vn < 0) {
            b.vx -= (1 + restPeg) * vn * nx;
            b.vy -= (1 + restPeg) * vn * ny;
            // Subtle organic deflection prevents vertical infinite bouncing on top of peg
            if (Math.abs(nx) < 0.08) b.vx += (_rand() < 0.5 ? -1 : 1) * 58 * _scale;
            pg.flash = 1.0;
            pg.pulse = 1.0;
            if (_rings.length < 40) {
              _rings.push({ x: pg.x, y: pg.y, r: pg.r * 1.1, maxR: pg.r * 4.4, col: _PAL.balls[pg.colIdx], life: 1 });
            }
            if (_sparks.length < 220) {
              for (let sk = 0; sk < 5; sk++) {
                const sa = Math.atan2(ny, nx) + (_rand() - 0.5) * 1.8;
                const ss = (90 + _rand() * 190) * _scale;
                _sparks.push({ x: pg.x + nx * pg.r, y: pg.y + ny * pg.r, vx: Math.cos(sa) * ss, vy: Math.sin(sa) * ss, col: _PAL.balls[pg.colIdx], life: 0.75 + _rand() * 0.25 });
              }
            }
            if (t - _lastPegSfxT > 0.042) {
              const ni = (pIdx + _noteIdx) % 10;
              sfx.note(_NOTES[ni], 0.24, 0.20, b.x / _W);
              _noteIdx++;
              _lastPegSfxT = t;
            }
          }
        }
      }

      // Physical vertical neon divider walls between bottom multiplier trays
      if (b.y + b.r >= _slotTop - 2) {
        for (let di = 1; di < _slots.length; di++) {
          const dxWall = _slots[di].x0;
          const capR = _divW * 0.72;
          // Rounded bumper cap at top of divider wall
          const cdx = b.x - dxWall;
          const cdy = b.y - _slotTop;
          const cMin = b.r + capR;
          const cd2 = cdx * cdx + cdy * cdy;
          if (cd2 < cMin * cMin && cd2 > 1e-6) {
            const cd = Math.sqrt(cd2);
            const nx = cdx / cd, ny = cdy / cd;
            b.x = dxWall + nx * (cMin + 0.3);
            b.y = _slotTop + ny * (cMin + 0.3);
            const vn = b.vx * nx + b.vy * ny;
            if (vn < 0) {
              b.vx -= (1 + restPeg) * vn * nx;
              b.vy -= (1 + restPeg) * vn * ny;
              if (Math.abs(nx) < 0.1) b.vx += (_rand() < 0.5 ? -1 : 1) * 55 * _scale;
            }
          } else if (b.y > _slotTop && Math.abs(b.x - dxWall) < b.r + _divW * 0.5) {
            if (b.x < dxWall) { b.x = dxWall - b.r - _divW * 0.5; b.vx = -Math.abs(b.vx) * restWall; }
            else { b.x = dxWall + b.r + _divW * 0.5; b.vx = Math.abs(b.vx) * restWall; }
          }
        }
      }

      // Velocity clamp
      const sp = Math.hypot(b.vx, b.vy);
      if (sp > _maxSpeed) {
        b.vx *= _maxSpeed / sp;
        b.vy *= _maxSpeed / sp;
      }

      // Anti-stuck watchdog
      if (sp < 50 * _scale && b.y < _slotTop) {
        b.stuckT += sdt;
        if (b.stuckT > 0.32) {
          b.vx += (_rand() < 0.5 ? -1 : 1) * 145 * _scale;
          b.vy += 120 * _scale;
          b.stuckT = 0;
        }
      } else {
        b.stuckT = 0;
      }

      // Bottom multiplier tray consumption (clean burst — NEVER leaks past FLOOR_Y or piles up!)
      if (b.y >= _slotTriggerY || b.age > 9.0) {
        const sIdx = _clamp(Math.floor((b.x - _wallL) / _slotW), 0, _slots.length - 1);
        const slot = _slots[sIdx];
        b.alive = false;
        slot.flash = 1.0;
        slot.hits++;
        _slotHits++;
        const pts = slot.mult * 10;
        _score += pts;
        if (slot.mult >= 5) {
          _scoreFlash = 1.0;
          _shake = Math.max(_shake, 4.5 * _scale);
        }
        // Keep steady exciting cascade without overloading screen
        if (_spawnQueue < 24 && _totalBalls < 600) {
          _spawnQueue += slot.mult >= 10 ? 3 : (slot.mult >= 5 ? 2 : 1);
        }
        _rings.push({ x: b.x, y: Math.min(b.y, _slotTriggerY), r: 10 * _scale, maxR: (slot.mult >= 5 ? 86 : 58) * _scale, col: slot.color, life: 1 });
        if (_sparks.length < 240) {
          const cnt = slot.mult >= 5 ? 14 : 8;
          for (let sk = 0; sk < cnt; sk++) {
            const sa = -Math.PI * 0.12 - _rand() * Math.PI * 0.76;
            const ss = (130 + _rand() * 260) * _scale;
            _sparks.push({ x: b.x, y: _slotTriggerY, vx: Math.cos(sa) * ss, vy: Math.sin(sa) * ss, col: slot.color, life: 0.9 });
          }
        }
        const existingPp = _popups.find(p => p.slotIdx === sIdx);
        if (existingPp) {
          existingPp.y = _slotTop - 14 * _scale;
          existingPp.text = `+${pts}`;
          existingPp.col = slot.color;
          existingPp.life = 1.0;
          existingPp.big = slot.mult >= 5;
        } else if (_popups.length < 8) {
          _popups.push({ slotIdx: sIdx, x: slot.cx, y: _slotTop - 14 * _scale, text: `+${pts}`, col: slot.color, life: 1.0, big: slot.mult >= 5 });
        }
        if (t - _lastSlotSfxT > 0.09) {
          if (slot.mult >= 5 && typeof sfx.chord === "function") {
            sfx.chord(slot.mult >= 10 ? 523.25 : 392.00, 0.28, slot.cx / _W);
          } else {
            sfx.note(_NOTES[slot.mult >= 3 ? 7 : 5], 0.30, 0.24, slot.cx / _W);
          }
          _lastSlotSfxT = t;
        }
        continue;
      }

      // Post-step hard containment safety clamp + telemetry
      b.x = _clamp(b.x, minX, maxX);
      b.y = _clamp(b.y, minY, maxY);
      const spAfter = Math.hypot(b.vx, b.vy);
      if (spAfter > _maxSpeedObserved) _maxSpeedObserved = spAfter;
      if (b.y - b.r < _hudBottom) _hudViolations++;
      if (b.x - b.r < _wallL - 0.5 || b.x + b.r > _wallR + 0.5) _wallViolations++;
      if (b.y + b.r > _floorY + 0.5) _floorViolations++;
    }

    // 2. Light ball-to-ball collision separation (smooth flow, no clumping)
    for (let i = 0; i < _balls.length; i++) {
      const a = _balls[i];
      if (!a.alive) continue;
      for (let j = i + 1; j < _balls.length; j++) {
        const b = _balls[j];
        if (!b.alive) continue;
        const dx = b.x - a.x, dy = b.y - a.y;
        const minD = a.r + b.r;
        const d2 = dx * dx + dy * dy;
        if (d2 < minD * minD && d2 > 1e-6) {
          const d = Math.sqrt(d2);
          const nx = dx / d, ny = dy / d;
          const overlap = (minD - d) * 0.52;
          a.x = _clamp(a.x - nx * overlap, minX, maxX);
          a.y = _clamp(a.y - ny * overlap, minY, maxY);
          b.x = _clamp(b.x + nx * overlap, minX, maxX);
          b.y = _clamp(b.y + ny * overlap, minY, maxY);
          const rvx = b.vx - a.vx, rvy = b.vy - a.vy;
          const vn = rvx * nx + rvy * ny;
          if (vn < 0) {
            const imp = -(1 + restBall) * vn * 0.5;
            a.vx -= imp * nx; a.vy -= imp * ny;
            b.vx += imp * nx; b.vy += imp * ny;
          }
        }
      }
    }

    _balls = _balls.filter(b => b.alive);
  }

  // Update visual trails, pegs, slots, sparks, rings, popups
  for (const b of _balls) {
    b.trail.push({ x: b.x, y: b.y });
    if (b.trail.length > 10) b.trail.shift();
  }
  for (const pg of _pegs) {
    pg.flash = Math.max(0, pg.flash - 4.8 * safeDt);
    pg.pulse = Math.max(0, pg.pulse - 6.0 * safeDt);
  }
  for (const sl of _slots) sl.flash = Math.max(0, sl.flash - 3.6 * safeDt);
  for (const sp of _sparks) {
    sp.x += sp.vx * safeDt; sp.y += sp.vy * safeDt;
    sp.vy += 420 * _scale * safeDt;
    sp.life -= 1.9 * safeDt;
  }
  _sparks = _sparks.filter(sp => sp.life > 0);
  for (const rg of _rings) {
    rg.life -= 2.8 * safeDt;
    rg.r += (rg.maxR - rg.r) * Math.min(1, 9.5 * safeDt);
  }
  _rings = _rings.filter(rg => rg.life > 0);
  for (const pp of _popups) {
    pp.y -= 62 * _scale * safeDt;
    pp.life -= 1.45 * safeDt;
  }
  _popups = _popups.filter(pp => pp.life > 0);
  _scoreFlash = Math.max(0, _scoreFlash - 3.2 * safeDt);
  _shake *= Math.pow(0.84, safeDt * 60);

  // ---------------- RENDER ----------------
  ctx.drawImage(_bgCv, 0, 0);

  ctx.save();
  // Clip playfield strictly inside neon walls so nothing ever spills onto HUD or outside borders
  _roundRectPath(ctx, _wallL + 2, _ceilY + 2, _wallR - _wallL - 4, _floorY - _ceilY - 4, Math.round(18 * _scale));
  ctx.clip();

  const ox = _shake > 0.35 ? (_rand() - 0.5) * 2 * _shake : 0;
  const oy = _shake > 0.35 ? (_rand() - 0.5) * 2 * _shake : 0;
  ctx.translate(ox, oy);

  // Top neon emitter nozzle strictly below CEILING_Y
  const nozY = _ceilY + Math.round(10 * _scale);
  _drawGlassPill(ctx, _nozzleX - 30 * _scale, _ceilY + 2, 60 * _scale, 18 * _scale, 9 * _scale, _PAL.pillBg, _PAL.wall, _PAL.wall, 0.25);
  ctx.fillStyle = _PAL.accent;
  ctx.beginPath(); ctx.arc(_nozzleX, nozY + 6 * _scale, 5 * _scale, 0, Math.PI * 2); ctx.fill();

  // Multiplier trays (bottom pockets with glowing background + divider walls)
  for (const sl of _slots) {
    const padS = _divW * 0.5;
    const sx = sl.x0 + padS, sw = sl.x1 - sl.x0 - padS * 2;
    const slGrad = ctx.createLinearGradient(0, _slotTop, 0, _floorY);
    slGrad.addColorStop(0.0, _hexToRgba(sl.color, 0.08 + sl.flash * 0.42));
    slGrad.addColorStop(1.0, _hexToRgba(sl.color, 0.34 + sl.flash * 0.46));
    ctx.fillStyle = slGrad;
    _roundRectPath(ctx, sx, _slotTop + 4 * _scale, sw, _slotH - 8 * _scale, 12 * _scale);
    ctx.fill();
    ctx.strokeStyle = _hexToRgba(sl.flash > 0.2 ? "#ffffff" : sl.color, 0.55 + sl.flash * 0.45);
    ctx.lineWidth = Math.max(2, 2.2 * _scale);
    ctx.stroke();

    ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.font = `800 ${Math.round((sl.mult >= 10 ? 32 : 27) * _scale)}px ${_FONT_STACK}`;
    ctx.fillStyle = sl.flash > 0.25 ? "#ffffff" : (sl.mult >= 10 ? "#fef08a" : "#f8fafc");
    ctx.fillText(sl.label, sl.cx, _slotTop + _slotH * 0.46, sw * 0.86);

    ctx.font = `700 ${Math.round(13 * _scale)}px ${_FONT_STACK}`;
    ctx.fillStyle = "rgba(226, 232, 240, 0.72)";
    ctx.fillText(`${sl.hits}`, sl.cx, _slotTop + _slotH * 0.74, sw * 0.80);
  }
  // Vertical neon divider walls + rounded bumper caps
  for (let di = 1; di < _slots.length; di++) {
    const dx = _slots[di].x0;
    ctx.fillStyle = _PAL.wall;
    _roundRectPath(ctx, dx - _divW * 0.5, _slotTop, _divW, _slotH, _divW * 0.5);
    ctx.fill();
    ctx.fillStyle = "#ffffff";
    ctx.beginPath(); ctx.arc(dx, _slotTop + 2 * _scale, _divW * 0.72, 0, Math.PI * 2); ctx.fill();
  }

  // Impact rings
  for (const rg of _rings) {
    ctx.globalAlpha = Math.max(0, rg.life * 0.82);
    ctx.strokeStyle = rg.col;
    ctx.lineWidth = Math.max(1.8, 3.2 * _scale * rg.life);
    ctx.beginPath(); ctx.arc(rg.x, rg.y, rg.r, 0, Math.PI * 2); ctx.stroke();
  }
  ctx.globalAlpha = 1;

  // Neon pegs (pre-rendered bloom sprites, expanding smoothly on hit)
  for (const pg of _pegs) {
    const spr = pg.flash > 0.15 ? _pegFlashSprites[pg.colIdx] : _pegSprites[pg.colIdx];
    const scl = 1.0 + pg.pulse * 0.34;
    const drawSz = spr.half * 2 * scl;
    ctx.drawImage(spr.cv, pg.x - drawSz * 0.5, pg.y - drawSz * 0.5, drawSz, drawSz);
  }

  // Holographic oscillating x2 gate (drawn above pegs so label stays crisp & unobstructed)
  const gx0 = _gateX - _gateW * 0.5, gy0 = _gateY - _gateH * 0.5;
  _drawGlassPill(ctx, gx0, gy0, _gateW, _gateH, _gateH * 0.5, "rgba(18, 22, 42, 0.88)", "rgba(254, 240, 138, 0.92)", _PAL.gold, 0.26);
  ctx.textAlign = "center"; ctx.textBaseline = "middle";
  ctx.font = `800 ${Math.round(13.5 * _scale)}px ${_FONT_STACK}`;
  ctx.fillStyle = "#fef9c3";
  ctx.fillText("x2 GATE", _gateX, _gateY + 0.5, _gateW * 0.85);

  // Motion trails (fast tapered comet dots — crisp and bright)
  for (const b of _balls) {
    const tr = b.trail;
    const col = _PAL.balls[b.colIdx];
    const n = tr.length;
    for (let ti = 0; ti < n - 1; ti++) {
      const f = (ti + 1) / n;
      ctx.globalAlpha = f * f * 0.42;
      ctx.fillStyle = col;
      ctx.beginPath();
      ctx.arc(tr[ti].x, tr[ti].y, b.r * f * 0.86, 0, Math.PI * 2);
      ctx.fill();
    }
  }
  ctx.globalAlpha = 1;

  // Glowing neon ball sprites
  for (const b of _balls) {
    const sp = _ballSprites[b.colIdx];
    ctx.drawImage(sp.cv, b.x - sp.half, b.y - sp.half);
  }

  // Sparks
  for (const sp of _sparks) {
    ctx.globalAlpha = Math.max(0, Math.min(1, sp.life));
    ctx.fillStyle = sp.col;
    const sr = Math.max(2, 4.2 * _scale * sp.life);
    ctx.beginPath(); ctx.arc(sp.x, sp.y, sr, 0, Math.PI * 2); ctx.fill();
  }
  ctx.globalAlpha = 1;

  // Floating score popups
  ctx.textAlign = "center"; ctx.textBaseline = "middle";
  for (const pp of _popups) {
    ctx.globalAlpha = Math.max(0, Math.min(1, pp.life));
    ctx.font = `800 ${Math.round((pp.big ? 28 : 20) * _scale)}px ${_FONT_STACK}`;
    ctx.strokeStyle = "rgba(4, 6, 16, 0.85)";
    ctx.lineWidth = Math.round(4 * _scale);
    ctx.strokeText(pp.text, pp.x, pp.y);
    ctx.fillStyle = pp.big ? "#fef08a" : "#ffffff";
    ctx.fillText(pp.text, pp.x, pp.y);
  }
  ctx.globalAlpha = 1;
  ctx.restore();

  // Glassmorphism Header & Live Counters strictly inside HUD band (0 .. _hudBottom)
  _drawHudHeader(
    ctx, _W, _H, _scale, _PAL, _hook,
    "BALLS", _totalBalls.toLocaleString("en-US"),
    "SCORE", _score.toLocaleString("en-US"),
    _scoreFlash
  );
};

window.__DEBUG_STATE__ = function() {
  return {
    template: "MULTIPLY_DROP",
    hudViolations: _hudViolations,
    wallViolations: _wallViolations,
    floorViolations: _floorViolations,
    maxSpeedObserved: Number(_maxSpeedObserved.toFixed(2)),
    maxSpeedLimit: Number(_maxSpeed.toFixed(2)),
    activeBallCount: _balls.length,
    maxActiveBallsObserved: _maxActiveObserved,
    totalBalls: _totalBalls,
    score: _score,
    slotHits: _slotHits,
    hudBottom: _hudBottom,
    ceilingY: _ceilY,
    floorY: _floorY,
    wallLeft: _wallL,
    wallRight: _wallR
  };
};
"""
)

STUDIO_RINGS_JS = (
    _STUDIO_COMMON_JS
    + r"""
const _PAL = __STUDIO_PALETTE_JSON__;
let _W, _H, _scale, _cx, _cy, _hudBottom, _ceilY, _floorY, _wallL, _wallR;
let _bgCv, _ballSprites, _rings, _ball, _trail, _sparks, _impactRings;
let _broken, _score, _noteIdx, _hook, _shake, _scoreFlash, _maxSpeed;
let _hudViolations, _wallViolations, _floorViolations, _maxSpeedObserved, _maxActiveObserved;

window.initGame = function(W, H, SEED, DURATION, HOOK_TITLE) {
  _W = W; _H = H; _scale = Math.min(W, H) / 720.0;
  _rngState = (SEED >>> 0) || 12345;
  _hook = String(HOOK_TITLE || "Can It Escape 8 Rings?").trim();
  _hudBottom = Math.round(H * 0.195);
  _ceilY = Math.round(H * 0.215);
  _wallL = Math.round(W * 0.055);
  _wallR = Math.round(W * 0.945);
  _floorY = Math.round(H * 0.875);
  _cx = (_wallL + _wallR) * 0.5;
  _cy = (_ceilY + _floorY) * 0.5;

  const maxR = Math.min(_wallR - _wallL, _floorY - _ceilY) * 0.44;
  const cols = ["#22d3ee", "#38bdf8", "#818cf8", "#c084fc", "#f472b6", "#fb923c", "#fbbf24", "#34d399"];
  _rings = [];
  for (let i = 0; i < 8; i++) {
    _rings.push({
      r: maxR * (0.30 + 0.70 * (i / 7)),
      ang: _rand() * Math.PI * 2,
      spd: (0.95 + i * 0.13) * (i % 2 === 0 ? 1 : -1),
      gap: 0.48 + i * 0.014,
      col: cols[i % cols.length],
      alive: true, flash: 0
    });
  }
  const br = Math.max(12, Math.round(14 * _scale));
  _ball = { x: _cx + 16 * _scale, y: _cy - 24 * _scale, vx: 290 * _scale, vy: -190 * _scale, r: br, colIdx: 0 };
  _maxSpeed = 880 * _scale;
  _bgCv = _buildStudioBackground(_W, _H, _scale, _PAL, _wallL, _wallR, _ceilY, _floorY);
  _ballSprites = _PAL.balls.map(c => _makeBallSprite(c, br));
  _trail = []; _sparks = []; _impactRings = [];
  _broken = 0; _score = 0; _noteIdx = 0; _shake = 0; _scoreFlash = 0;
  _hudViolations = 0; _wallViolations = 0; _floorViolations = 0;
  _maxSpeedObserved = 0; _maxActiveObserved = 1;
};

window.stepAndDraw = function(ctx, t, dt, frameIdx, sfx) {
  const safeDt = Math.min(0.05, Math.max(0.001, dt));
  const sub = 6, sdt = safeDt / sub;
  const minX = _wallL + _ball.r, maxX = _wallR - _ball.r;
  const minY = _ceilY + _ball.r, maxY = _floorY - _ball.r;

  for (let s = 0; s < sub; s++) {
    for (const rg of _rings) {
      if (rg.alive) {
        rg.ang = (rg.ang + rg.spd * sdt) % (Math.PI * 2);
        rg.flash = Math.max(0, rg.flash - 4.5 * sdt);
      }
    }
    _ball.vy += 740 * _scale * sdt;
    _ball.x += _ball.vx * sdt;
    _ball.y += _ball.vy * sdt;

    const act = _rings.find(r => r.alive);
    if (act) {
      const dx = _ball.x - _cx, dy = _ball.y - _cy;
      const dist = Math.hypot(dx, dy) + 1e-6;
      if (dist + _ball.r >= act.r) {
        const ang = (Math.atan2(dy, dx) + Math.PI * 2) % (Math.PI * 2);
        let diff = (ang - act.ang + Math.PI) % (Math.PI * 2);
        if (diff < 0) diff += Math.PI * 2;
        diff -= Math.PI;
        if (Math.abs(diff) <= act.gap * 0.56) {
          act.alive = false; _broken++; _score += _broken * 150; _scoreFlash = 1.0;
          _shake = 8 * _scale;
          _ball.colIdx = _broken % _PAL.balls.length;
          if (typeof sfx.chord === "function") sfx.chord(_NOTES[(_broken + 2) % 8], 0.30, 0.5);
          else sfx.shatter(0.32);
          sfx.bass(0.24);
          _impactRings.push({ x: _cx, y: _cy, r: act.r, maxR: act.r + 75 * _scale, col: act.col, life: 1 });
          for (let k = 0; k < 28; k++) {
            const pa = (k / 28) * Math.PI * 2;
            const ps = (120 + _rand() * 260) * _scale;
            _sparks.push({ x: _cx + Math.cos(pa) * act.r, y: _cy + Math.sin(pa) * act.r, vx: Math.cos(pa) * ps, vy: Math.sin(pa) * ps, col: act.col, life: 1 });
          }
        } else {
          const nx = dx / dist, ny = dy / dist;
          _ball.x = _cx + nx * (act.r - _ball.r - 0.5);
          _ball.y = _cy + ny * (act.r - _ball.r - 0.5);
          const vn = _ball.vx * nx + _ball.vy * ny;
          if (vn > 0) {
            _ball.vx -= 1.72 * vn * nx; _ball.vy -= 1.72 * vn * ny;
            const boost = Math.hypot(_ball.vx, _ball.vy);
            if (boost < 420 * _scale) { const k = (420 * _scale) / Math.max(1, boost); _ball.vx *= k; _ball.vy *= k; }
            act.flash = 1; _shake = Math.max(_shake, 2.5 * _scale); _score += 10;
            sfx.note(_NOTES[_noteIdx % 11], 0.24, 0.24, _ball.x / _W);
            _noteIdx++;
          }
        }
      }
    } else {
      if (_ball.x < minX) { _ball.x = minX; _ball.vx = Math.abs(_ball.vx) * 0.72; sfx.note(_NOTES[_noteIdx % 11], 0.22, 0.20, 0.25); _noteIdx++; _score += 25; }
      if (_ball.x > maxX) { _ball.x = maxX; _ball.vx = -Math.abs(_ball.vx) * 0.72; sfx.note(_NOTES[_noteIdx % 11], 0.22, 0.20, 0.75); _noteIdx++; _score += 25; }
      if (_ball.y < minY) { _ball.y = minY; _ball.vy = Math.abs(_ball.vy) * 0.68; sfx.note(_NOTES[_noteIdx % 11], 0.22, 0.20, 0.5); _noteIdx++; _score += 25; }
      if (_ball.y > maxY) { _ball.y = maxY; _ball.vy = -Math.max(460 * _scale, Math.abs(_ball.vy) * 0.72); sfx.note(_NOTES[_noteIdx % 11], 0.22, 0.20, 0.5); _noteIdx++; _score += 25; }
    }
    const sp = Math.hypot(_ball.vx, _ball.vy);
    if (sp > _maxSpeed) { _ball.vx *= _maxSpeed / sp; _ball.vy *= _maxSpeed / sp; }
    _ball.x = _clamp(_ball.x, minX, maxX);
    _ball.y = _clamp(_ball.y, minY, maxY);
    const spAfter = Math.hypot(_ball.vx, _ball.vy);
    if (spAfter > _maxSpeedObserved) _maxSpeedObserved = spAfter;
    if (_ball.y - _ball.r < _hudBottom) _hudViolations++;
    if (_ball.x - _ball.r < _wallL - 0.5 || _ball.x + _ball.r > _wallR + 0.5) _wallViolations++;
    if (_ball.y + _ball.r > _floorY + 0.5) _floorViolations++;
  }

  _trail.push({ x: _ball.x, y: _ball.y });
  if (_trail.length > 18) _trail.shift();
  for (const sp of _sparks) { sp.x += sp.vx * safeDt; sp.y += sp.vy * safeDt; sp.vy += 320 * _scale * safeDt; sp.life -= 1.6 * safeDt; }
  _sparks = _sparks.filter(sp => sp.life > 0);
  for (const rg of _impactRings) { rg.life -= 2.2 * safeDt; rg.r += (rg.maxR - rg.r) * Math.min(1, 6 * safeDt); }
  _impactRings = _impactRings.filter(rg => rg.life > 0);
  _scoreFlash = Math.max(0, _scoreFlash - 3 * safeDt);
  _shake *= Math.pow(0.85, safeDt * 60);

  ctx.drawImage(_bgCv, 0, 0);
  ctx.save();
  _roundRectPath(ctx, _wallL + 2, _ceilY + 2, _wallR - _wallL - 4, _floorY - _ceilY - 4, Math.round(18 * _scale));
  ctx.clip();
  const ox = _shake > 0.3 ? (_rand() - 0.5) * 2 * _shake : 0;
  const oy = _shake > 0.3 ? (_rand() - 0.5) * 2 * _shake : 0;
  ctx.translate(ox, oy);

  for (const rg of _rings) {
    if (!rg.alive) continue;
    ctx.beginPath();
    ctx.arc(_cx, _cy, rg.r, rg.ang + rg.gap * 0.5, rg.ang - rg.gap * 0.5 + Math.PI * 2);
    ctx.strokeStyle = _hexToRgba(rg.col, 0.28);
    ctx.lineWidth = Math.round(18 * _scale);
    ctx.lineCap = "round"; ctx.stroke();
    ctx.strokeStyle = rg.flash > 0.2 ? "#ffffff" : rg.col;
    ctx.lineWidth = Math.max(7, Math.round(8.5 * _scale));
    ctx.stroke();
  }
  for (const ir of _impactRings) {
    ctx.globalAlpha = Math.max(0, ir.life * 0.75);
    ctx.strokeStyle = ir.col;
    ctx.lineWidth = Math.max(2, 4 * _scale * ir.life);
    ctx.beginPath(); ctx.arc(ir.x, ir.y, ir.r, 0, Math.PI * 2); ctx.stroke();
  }
  ctx.globalAlpha = 1;
  for (let i = 0; i < _trail.length; i++) {
    const f = (i + 1) / _trail.length;
    ctx.globalAlpha = f * 0.48;
    ctx.fillStyle = _PAL.balls[_ball.colIdx];
    ctx.beginPath(); ctx.arc(_trail[i].x, _trail[i].y, _ball.r * f * 0.85, 0, Math.PI * 2); ctx.fill();
  }
  ctx.globalAlpha = 1;
  const spb = _ballSprites[_ball.colIdx];
  ctx.drawImage(spb.cv, _ball.x - spb.half, _ball.y - spb.half);
  for (const sp of _sparks) {
    ctx.globalAlpha = Math.max(0, sp.life);
    ctx.fillStyle = sp.col;
    ctx.beginPath(); ctx.arc(sp.x, sp.y, 4.5 * _scale * sp.life, 0, Math.PI * 2); ctx.fill();
  }
  ctx.globalAlpha = 1;
  ctx.restore();

  _drawHudHeader(
    ctx, _W, _H, _scale, _PAL, _hook,
    "RINGS", `${_broken} / 8`,
    "SCORE", _score.toLocaleString("en-US"),
    _scoreFlash
  );
};

window.__DEBUG_STATE__ = function() {
  return {
    template: "BOUNCING_RING",
    hudViolations: _hudViolations,
    wallViolations: _wallViolations,
    floorViolations: _floorViolations,
    maxSpeedObserved: Number(_maxSpeedObserved.toFixed(2)),
    maxSpeedLimit: Number(_maxSpeed.toFixed(2)),
    activeBallCount: 1,
    maxActiveBallsObserved: _maxActiveObserved,
    totalBalls: 1,
    score: _score,
    slotHits: _broken,
    hudBottom: _hudBottom,
    ceilingY: _ceilY,
    floorY: _floorY,
    wallLeft: _wallL,
    wallRight: _wallR
  };
};
"""
)

STUDIO_ARENA_JS = (
    _STUDIO_COMMON_JS
    + r"""
const _PAL = __STUDIO_PALETTE_JSON__;
let _W, _H, _scale, _cx, _cy, _arenaR, _hudBottom, _ceilY, _floorY, _wallL, _wallR;
let _bgCv, _sprites, _fighters, _sparks, _rings, _hook, _shake, _scoreFlash, _noteIdx, _maxSpeed, _clashes;
let _hudViolations, _wallViolations, _floorViolations, _maxSpeedObserved, _winner;

window.initGame = function(W, H, SEED, DURATION, HOOK_TITLE) {
  _W = W; _H = H; _scale = Math.min(W, H) / 720.0;
  _rngState = (SEED >>> 0) || 7777;
  _hook = String(HOOK_TITLE || "Cyan vs Magenta Clash").trim();
  _hudBottom = Math.round(H * 0.195);
  _ceilY = Math.round(H * 0.215);
  _wallL = Math.round(W * 0.055);
  _wallR = Math.round(W * 0.945);
  _floorY = Math.round(H * 0.875);
  _cx = (_wallL + _wallR) * 0.5;
  _cy = (_ceilY + _floorY) * 0.5;
  _arenaR = Math.min(_wallR - _wallL, _floorY - _ceilY) * 0.43;
  _maxSpeed = 900 * _scale;
  const fr = Math.round(30 * _scale);
  _bgCv = _buildStudioBackground(_W, _H, _scale, _PAL, _wallL, _wallR, _ceilY, _floorY);
  _sprites = [_makeBallSprite("#22d3ee", fr), _makeBallSprite("#f472b6", fr)];
  _fighters = [
    { name: "CYAN", x: _cx - 120 * _scale, y: _cy - 40 * _scale, vx: 340 * _scale, vy: 210 * _scale, r: fr, col: "#22d3ee", hp: 100, trail: [] },
    { name: "MAGENTA", x: _cx + 120 * _scale, y: _cy + 40 * _scale, vx: -340 * _scale, vy: -190 * _scale, r: fr, col: "#f472b6", hp: 100, trail: [] }
  ];
  _sparks = []; _rings = []; _shake = 0; _scoreFlash = 0; _noteIdx = 0; _clashes = 0; _winner = "";
  _hudViolations = 0; _wallViolations = 0; _floorViolations = 0; _maxSpeedObserved = 0;
};

window.stepAndDraw = function(ctx, t, dt, frameIdx, sfx) {
  const safeDt = Math.min(0.05, Math.max(0.001, dt));
  const sub = 6, sdt = safeDt / sub;
  const minX = _wallL + _fighters[0].r, maxX = _wallR - _fighters[0].r;
  const minY = _ceilY + _fighters[0].r, maxY = _floorY - _fighters[0].r;

  for (let s = 0; s < sub; s++) {
    for (const f of _fighters) {
      f.x += f.vx * sdt; f.y += f.vy * sdt;
      const dx = f.x - _cx, dy = f.y - _cy;
      const dist = Math.hypot(dx, dy) + 1e-6;
      if (dist + f.r > _arenaR) {
        const nx = dx / dist, ny = dy / dist;
        f.x = _cx + nx * (_arenaR - f.r);
        f.y = _cy + ny * (_arenaR - f.r);
        const vn = f.vx * nx + f.vy * ny;
        if (vn > 0) {
          f.vx -= 1.72 * vn * nx;
          f.vy -= 1.72 * vn * ny;
          // Slight inward organic bias prevents symmetrical non-intersecting orbits
          const kick = (_rand() - 0.5) * 150 * _scale;
          f.vx += (-ny) * kick - nx * 45 * _scale;
          f.vy += nx * kick - ny * 45 * _scale;
          sfx.note(_NOTES[_noteIdx % 10], 0.20, 0.16, f.x / _W);
          _noteIdx++;
        }
      }
      const sp = Math.hypot(f.vx, f.vy);
      if (sp > _maxSpeed) { f.vx *= _maxSpeed / sp; f.vy *= _maxSpeed / sp; }
      if (sp < 260 * _scale) { const k = (260 * _scale) / Math.max(1, sp); f.vx *= k; f.vy *= k; }
      f.x = _clamp(f.x, minX, maxX); f.y = _clamp(f.y, minY, maxY);
      if (f.y - f.r < _hudBottom) _hudViolations++;
      if (f.x - f.r < _wallL - 0.5 || f.x + f.r > _wallR + 0.5) _wallViolations++;
      if (f.y + f.r > _floorY + 0.5) _floorViolations++;
      if (Math.hypot(f.vx, f.vy) > _maxSpeedObserved) _maxSpeedObserved = Math.hypot(f.vx, f.vy);
    }
    const a = _fighters[0], b = _fighters[1];
    const dx = b.x - a.x, dy = b.y - a.y;
    const dist = Math.hypot(dx, dy) + 1e-6;
    const minD = a.r + b.r;
    if (dist < minD) {
      const nx = dx / dist, ny = dy / dist;
      const ov = (minD - dist) * 0.5;
      a.x -= nx * ov; a.y -= ny * ov; b.x += nx * ov; b.y += ny * ov;
      const vn = (b.vx - a.vx) * nx + (b.vy - a.vy) * ny;
      if (vn < 0) {
        const imp = -1.68 * vn * 0.5;
        a.vx -= imp * nx; a.vy -= imp * ny; b.vx += imp * nx; b.vy += imp * ny;
        _clashes++; _shake = 6 * _scale; _scoreFlash = 1.0;
        const dmg = 3 + Math.floor(_rand() * 5);
        if (_winner === "") {
          if (_rand() < 0.5) a.hp = Math.max(0, a.hp - dmg);
          else b.hp = Math.max(0, b.hp - dmg);
          if (a.hp === 0) _winner = "MAGENTA";
          if (b.hp === 0) _winner = "CYAN";
        }
        const mx = (a.x + b.x) * 0.5, my = (a.y + b.y) * 0.5;
        _rings.push({ x: mx, y: my, r: 12 * _scale, maxR: 92 * _scale, col: "#fef08a", life: 1 });
        for (let k = 0; k < 12; k++) {
          const sa = _rand() * Math.PI * 2, ss = (140 + _rand() * 240) * _scale;
          _sparks.push({ x: mx, y: my, vx: Math.cos(sa) * ss, vy: Math.sin(sa) * ss, col: k % 2 === 0 ? "#22d3ee" : "#f472b6", life: 0.9 });
        }
        if (typeof sfx.chord === "function") sfx.chord(_NOTES[_noteIdx % 9], 0.25, mx / _W);
        else sfx.note(_NOTES[_noteIdx % 9], 0.25, 0.24, mx / _W);
        _noteIdx++;
      }
    }
  }
  for (const f of _fighters) { f.trail.push({ x: f.x, y: f.y }); if (f.trail.length > 16) f.trail.shift(); }
  for (const sp of _sparks) { sp.x += sp.vx * safeDt; sp.y += sp.vy * safeDt; sp.life -= 1.8 * safeDt; }
  _sparks = _sparks.filter(sp => sp.life > 0);
  for (const rg of _rings) { rg.life -= 2.4 * safeDt; rg.r += (rg.maxR - rg.r) * Math.min(1, 8 * safeDt); }
  _rings = _rings.filter(rg => rg.life > 0);
  _scoreFlash = Math.max(0, _scoreFlash - 3 * safeDt);
  _shake *= Math.pow(0.85, safeDt * 60);

  ctx.drawImage(_bgCv, 0, 0);
  ctx.save();
  _roundRectPath(ctx, _wallL + 2, _ceilY + 2, _wallR - _wallL - 4, _floorY - _ceilY - 4, Math.round(18 * _scale));
  ctx.clip();
  ctx.beginPath(); ctx.arc(_cx, _cy, _arenaR, 0, Math.PI * 2);
  ctx.strokeStyle = "rgba(56,189,248,0.28)"; ctx.lineWidth = Math.round(16 * _scale); ctx.stroke();
  ctx.strokeStyle = _PAL.wall; ctx.lineWidth = Math.max(4, Math.round(5 * _scale)); ctx.stroke();
  for (const rg of _rings) {
    ctx.globalAlpha = Math.max(0, rg.life); ctx.strokeStyle = rg.col; ctx.lineWidth = Math.max(2, 4 * _scale * rg.life);
    ctx.beginPath(); ctx.arc(rg.x, rg.y, rg.r, 0, Math.PI * 2); ctx.stroke();
  }
  ctx.globalAlpha = 1;
  _fighters.forEach((f, idx) => {
    for (let i = 0; i < f.trail.length; i++) {
      const fr = (i + 1) / f.trail.length;
      ctx.globalAlpha = fr * 0.42; ctx.fillStyle = f.col;
      ctx.beginPath(); ctx.arc(f.trail[i].x, f.trail[i].y, f.r * fr * 0.85, 0, Math.PI * 2); ctx.fill();
    }
    ctx.globalAlpha = 1;
    ctx.drawImage(_sprites[idx].cv, f.x - _sprites[idx].half, f.y - _sprites[idx].half);
  });
  for (const sp of _sparks) {
    ctx.globalAlpha = Math.max(0, sp.life); ctx.fillStyle = sp.col;
    ctx.beginPath(); ctx.arc(sp.x, sp.y, 4.5 * _scale * sp.life, 0, Math.PI * 2); ctx.fill();
  }
  ctx.globalAlpha = 1;
  ctx.restore();

  const label = _winner ? `${_winner} WINS` : _hook;
  _drawHudHeader(
    ctx, _W, _H, _scale, _PAL, label,
    "CYAN", `${_fighters[0].hp} HP`,
    "MAGENTA", `${_fighters[1].hp} HP`,
    _scoreFlash
  );
};

window.__DEBUG_STATE__ = function() {
  return {
    template: "BATTLE_ARENA",
    hudViolations: _hudViolations,
    wallViolations: _wallViolations,
    floorViolations: _floorViolations,
    maxSpeedObserved: Number(_maxSpeedObserved.toFixed(2)),
    maxSpeedLimit: Number(_maxSpeed.toFixed(2)),
    activeBallCount: 2,
    maxActiveBallsObserved: 2,
    totalBalls: 2,
    score: _clashes * 10,
    slotHits: _clashes,
    hudBottom: _hudBottom,
    ceilingY: _ceilY,
    floorY: _floorY,
    wallLeft: _wallL,
    wallRight: _wallR
  };
};
"""
)


def build_studio_game_js(template: str = "MULTIPLY_DROP", palette_key: str = "cyber_cyan") -> str:
    """Assemble a self-contained Studio Neon Physics JS template with the chosen palette."""
    up = str(template or "MULTIPLY_DROP").strip().upper()
    if "BOUNCING_RING" in up or "RING" in up:
        src = STUDIO_RINGS_JS
    elif "BATTLE_ARENA" in up or "ARENA" in up:
        src = STUDIO_ARENA_JS
    else:
        src = STUDIO_PLINKO_JS
    pal = STUDIO_PALETTES.get(palette_key) or STUDIO_PALETTES["cyber_cyan"]
    return src.replace("__STUDIO_PALETTE_JSON__", json.dumps(pal, ensure_ascii=True))


# Default flagship fallback JS (contains _scale = Math.min(W, H) / 720.0, zero Thai, zero ?!)
FALLBACK_JS = build_studio_game_js("MULTIPLY_DROP", "cyber_cyan")

HTML_SHELL = r"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
html, body { margin: 0; padding: 0; background: #040610; overflow: hidden; }
canvas { display: block; width: __W__px; height: __H__px; }
</style>
</head>
<body>
<canvas id="c" width="__W__" height="__H__"></canvas>
<script>
window.__SFX_EVENTS__ = [];
window.__LAST_ERR__ = "";
const _canvas = document.getElementById("c");
const _ctx = _canvas.getContext("2d");

function _makeSfx(tNow) {
  return {
    note: function(freq, dur, gain, pan) {
      window.__SFX_EVENTS__.push({
        t: tNow, type: "note",
        freq: Number(freq) || 523.25,
        dur: Number(dur) || 0.24,
        gain: Number(gain) || 0.22,
        pan: (typeof pan === "number" && isFinite(pan)) ? Math.max(0, Math.min(1, pan)) : 0.5
      });
    },
    chord: function(freq, gain, pan) {
      window.__SFX_EVENTS__.push({
        t: tNow, type: "chord",
        freq: Number(freq) || 523.25,
        dur: 0.55,
        gain: Number(gain) || 0.26,
        pan: (typeof pan === "number" && isFinite(pan)) ? Math.max(0, Math.min(1, pan)) : 0.5
      });
    },
    bass: function(gain) {
      window.__SFX_EVENTS__.push({ t: tNow, type: "bass", freq: 92, dur: 0.30, gain: Number(gain) || 0.26, pan: 0.5 });
    },
    shatter: function(gain, pan) {
      window.__SFX_EVENTS__.push({
        t: tNow, type: "shatter", freq: 523.25, dur: 0.50, gain: Number(gain) || 0.28,
        pan: (typeof pan === "number" && isFinite(pan)) ? Math.max(0, Math.min(1, pan)) : 0.5
      });
    },
    tick: function(gain, pan) {
      window.__SFX_EVENTS__.push({
        t: tNow, type: "tick", freq: 783.99, dur: 0.14, gain: Number(gain) || 0.16,
        pan: (typeof pan === "number" && isFinite(pan)) ? Math.max(0, Math.min(1, pan)) : 0.5
      });
    }
  };
}

__GAME_JS__

window.__BOOT__ = function(seed, dur, hookTitle) {
  window.__SFX_EVENTS__ = [];
  window.__LAST_ERR__ = "";
  try {
    if (typeof window.initGame !== "function" || typeof window.stepAndDraw !== "function") {
      throw new Error("Missing window.initGame or window.stepAndDraw");
    }
    window.initGame(__W__, __H__, seed, dur, hookTitle);
    return { ok: true };
  } catch (e) {
    window.__LAST_ERR__ = String(e && e.stack ? e.stack : e);
    return { ok: false, err: window.__LAST_ERR__ };
  }
};

window.__FRAME__ = function(tNow, dt, frameIdx) {
  try {
    window.stepAndDraw(_ctx, tNow, dt, frameIdx, _makeSfx(tNow));
    return _canvas.toDataURL("image/jpeg", 0.90);
  } catch (e) {
    window.__LAST_ERR__ = String(e && e.stack ? e.stack : e);
    return "ERR:" + window.__LAST_ERR__;
  }
};

window.__GET_DEBUG__ = function() {
  try {
    return typeof window.__DEBUG_STATE__ === "function" ? window.__DEBUG_STATE__() : null;
  } catch (e) {
    return null;
  }
};
</script>
</body>
</html>
"""


def _sanitize_punct(text: str) -> str:
    s = str(text or "").strip()
    s = re.sub(r"[!！]{2,}", "!", s)
    s = re.sub(r"[?？]{2,}", "?", s)
    s = re.sub(r"!\?|\?!", "", s)
    return s.strip()


def _sanitize_thai_punct(text: str) -> str:
    """Backwards-compatible alias kept for callers/tests."""
    return _sanitize_punct(text)


def enforce_english_only(text: str, fallback: str = "Neon Physics ASMR") -> str:
    """Strip Thai characters and stacked punctuation; return fallback if fewer than 3 ASCII letters remain."""
    s = THAI_CHAR_RE.sub(" ", str(text or ""))
    s = _sanitize_punct(s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n[ \t]+", "\n", s)
    s = re.sub(r"[ \t]+\n", "\n", s).strip()
    if len(re.findall(r"[A-Za-z]", s)) < 3:
        return fallback
    return s


def ensure_english_hashtags(caption: str) -> str:
    """Guarantee viral Global English hashtags appear in Mode 08 caption text."""
    base = enforce_english_only(
        caption,
        "Satisfying neon physics ASMR simulation. Turn sound ON!",
    )
    required = ("#oddlysatisfying", "#physics", "#asmr", "#simulation", "#shorts")
    low = base.lower()
    missing = [h for h in required if h not in low]
    if missing:
        base = f"{base}\n{' '.join(required)}"
    return base


def select_studio_template(style_label: str) -> str:
    up = str(style_label or "").upper()
    if "BOUNCING_RING" in up:
        return "BOUNCING_RING"
    if "BATTLE_ARENA" in up:
        return "BATTLE_ARENA"
    return "MULTIPLY_DROP"


def clean_json_text(raw: str) -> str:
    from gemini_client import clean_json_fence

    return clean_json_fence(raw)


def call_hydrogen_json(prompt_text: str, keys: list[str], *, require_js_code: bool = True):
    from gemini_client import generate_content_with_rotation, parse_json_lenient

    models_to_try = list(dict.fromkeys(["gemini-4-helium", "gemini-2.5-flash", "gemini-3.1-flash-lite"]))

    def _validate(raw_t: str):
        obj, ok = parse_json_lenient(raw_t, expect="dict")
        if ok and isinstance(obj, dict):
            if not require_js_code or obj.get("js_code"):
                return True, obj, ""
        return False, None, "missing_fields"

    _, meta = generate_content_with_rotation(
        prompt_text,
        models=models_to_try,
        keys=keys,
        temperature=0.82,
        response_mime_type="application/json",
        timeout=90,
        max_transient_per_model=2,
        transient_sleep_sec=2.5,
        timeout_breaks_model=True,
        validator=_validate,
        on_attempt=lambda mdl, idx, tot: print(
            f"🚀 Calling {mdl} (key #{idx}/{tot}) for Mode 08 Studio metadata...", flush=True
        ),
    )
    if meta.get("ok") and isinstance(meta.get("value"), dict):
        obj = meta["value"]
        print(
            f"✅ Gemini generated Mode 08 config via {meta['model']} (key #{meta['key_index'] + 1}): {obj.get('game_title', '-')}",
            flush=True,
        )
        return obj
    return None


def call_studio_theme_json(template: str, keys: list[str]):
    """Ask free Gemini for fresh English viral hook/title/caption + palette for our airtight Studio engine."""
    pal_names = ", ".join(STUDIO_PALETTES.keys())
    prompt = (
        "You are a viral Global English YouTube Shorts / TikTok Physics ASMR creative director.\n"
        f"Simulation template: {template} (9:16 Studio Neon Physics ASMR, pentatonic marimba/kalimba audio).\n"
        "Generate a fresh, scroll-stopping 100% ENGLISH metadata JSON.\n"
        "Rules:\n"
        "- STRICTLY 100% ENGLISH ONLY. Zero Thai characters.\n"
        "- hook_title: 2-5 punchy words (<= 28 chars), curiosity-inducing, e.g. 'Wait For 400 Balls...', 'Which Multiplier Wins?'.\n"
        "- game_title: short clean English title (<= 48 chars).\n"
        "- caption: 1-2 short English lines + hashtags #oddlysatisfying #physics #asmr #simulation #shorts.\n"
        "- No stacked ?? or !! punctuation.\n"
        f"- palette: pick exactly one from [{pal_names}].\n\n"
        'Return strictly JSON: {"game_title": "...", "hook_title": "...", "caption": "...", "palette": "cyber_cyan"}'
    )
    return call_hydrogen_json(prompt, keys, require_js_code=False)


def build_generation_prompt(user_prompt: str, style_label: str) -> str:
    """Build a 100% English technical generation prompt for custom user physics prompts."""
    if user_prompt:
        concept = f"Custom user physics concept: {user_prompt}"
    else:
        up = str(style_label or "").upper()
        if "BOUNCING_RING" in up:
            concept = "Neon ball bouncing inside 8 spinning rings with gaps that shatter one by one with sparks."
        elif "BATTLE_ARENA" in up:
            concept = "Two glowing neon balls (CYAN vs MAGENTA) clashing inside a circular arena with HP counters."
        elif "MULTIPLY_DROP" in up:
            concept = "Neon Plinko multiplier cascade: balls drop through staggered glowing pegs into physical x2/x3/x5/x10 trays and cleanly vanish on scoring."
        elif "SCALE_SIMULATION" in up:
            concept = "Exponential neon scale simulation with smooth camera zoom and glowing English milestone markers."
        else:
            concept = "Viral oddly satisfying neon Plinko multiplier drop with glowing pegs, vertical divider trays (x2/x3/x5/x10), and clean ball consumption."

    return f"""# ROLE: Global Viral Studio Neon Physics & HTML5 2D Canvas Engineer
Design and write pure JavaScript for a {DURATION_SEC}-second {W}x{H} ({ASPECT_RATIO}) oddly satisfying neon physics ASMR simulation.

## Concept:
{concept}

## STRICT ENGINEERING REQUIREMENTS:
1. Return pure JavaScript in "js_code" defining two globals:
   - window.initGame = function(W, H, SEED, DURATION, HOOK_TITLE) {{ ... }}
   - window.stepAndDraw = function(ctx, t, dt, frameIdx, sfx) {{ ... }}
2. Deterministic physics only (LCG PRNG seeded from SEED, fixed dt, sub-stepping >= 6). No requestAnimationFrame, setInterval, setTimeout, fetch, AudioContext, or external libraries.
3. **100% GLOBAL ENGLISH ONLY**: Every single on-screen text string, hook_title, game_title, caption, counter ("BALLS: 120", "SCORE: 1,450"), and slot label MUST be crisp English. ZERO Thai characters anywhere.
4. **Airtight Containment & Physics**:
   - Hard left/right neon walls AND a hard ceiling rail strictly BELOW the top HUD zone (`y >= H * 0.215`). Balls MUST NEVER overlap top header text.
   - Bottom multiplier trays (`x2/x3/x5/x10`) with physical vertical divider walls. When a ball enters a tray, trigger a flash/spark/score update and REMOVE/consume the ball cleanly (NEVER leak below bottom edge, NEVER pile up messy garbage balls).
   - Restitution strictly `0.55-0.75` and velocity clamp so movement stays smooth and hypnotic.
5. **Studio Neon Visuals & Symmetry**:
   - **Never call ctx.scale(sx, sy) with sx != sy**. Scale radii/balls uniformly using `Math.min(W, H)` so circles never warp.
   - Deep radial-gradient dark studio background + subtle architectural grid (NO flat black).
   - Glassmorphism / Neon Pill top header & stat pills (NO harsh red rectangle boxes). Font: `"Liberation Sans", "DejaVu Sans", Arial, sans-serif` with `maxWidth`.
   - Motion trails, pre-rendered soft glow/bloom, expanding peg hit rings, and spark particles.
6. **ASMR Pentatonic Audio**:
   - Use sfx.note(freq, dur, gain, pan) with C-major pentatonic frequencies (261.63, 293.66, 329.63, 392.0, 440.0, 523.25, 587.33, 659.25, 783.99, 880.0) and sfx.chord(freq, gain, pan) for multiplier/bonus hits.
   - No stacked `?` or `!` punctuation (`?!`, `!!`, `??`).

Return strictly JSON:
{{
  "game_title": "Short English title",
  "hook_title": "Short English hook <= 28 chars (no ?? or !!)",
  "caption": "1-2 short English lines + #oddlysatisfying #physics #asmr #simulation #shorts",
  "js_code": "// Pure JS defining window.initGame and window.stepAndDraw"
}}"""


def _check_physics_frames_active(
    sample_jpegs: list[bytes],
    expected_size: tuple[int, int] | None = None,
) -> tuple[bool, str]:
    """Verify sampled canvas frames match expected size (if given), have non-blank playfield content, and move."""
    if len(sample_jpegs) < 2:
        return False, "Not enough sampled frames for activity check"
    import io
    from PIL import Image, ImageChops, ImageStat

    playfields = []
    max_std = 0.0
    for jb in sample_jpegs:
        with Image.open(io.BytesIO(jb)) as im:
            rgb = im.convert("RGB")
            iw, ih = rgb.size
            if expected_size is not None and (iw, ih) != tuple(expected_size):
                return False, f"Canvas frame size mismatch: got {iw}x{ih}, expected {expected_size[0]}x{expected_size[1]}"
            crop = rgb.crop((0, int(ih * 0.21), iw, int(ih * 0.89)))
            st = ImageStat.Stat(crop)
            max_std = max(max_std, max(st.stddev))
            playfields.append(crop)

    if max_std < 8.0:
        return False, f"Canvas playfield appears blank (max_stddev={max_std:.2f})"

    max_diff = 0.0
    first_pf = playfields[0]
    for pf in playfields[1:]:
        diff_im = ImageChops.difference(first_pf, pf)
        mean_diff = sum(ImageStat.Stat(diff_im).mean) / 3.0
        max_diff = max(max_diff, mean_diff)
    if max_diff < 1.5:
        return False, f"Canvas appears frozen/static (max_diff={max_diff:.2f})"
    return True, ""


def quantize_pentatonic_freq(freq: float) -> float:
    """Snap any input frequency to the nearest note in the C-major pentatonic scale."""
    try:
        f = float(freq)
    except Exception:
        return PENTATONIC_SCALE_HZ[5]
    if not math.isfinite(f) or f <= 0:
        return PENTATONIC_SCALE_HZ[5]
    # Octave-fold smoothly into our studio marimba range [261.63, 1318.51]
    while f < PENTATONIC_SCALE_HZ[0] * 0.9:
        f *= 2.0
    while f > PENTATONIC_SCALE_HZ[-1] * 1.1:
        f *= 0.5
    return min(PENTATONIC_SCALE_HZ, key=lambda n: abs(math.log2(f / n)))


def ensure_continuous_sfx_events(events: list, dur_sec: float, max_gap_sec: float = 2.0) -> list:
    """Insert gentle pentatonic pulse notes across any silent gap > max_gap_sec + 0.2s."""
    notes = PENTATONIC_SCALE_HZ[:8]
    cleaned = sorted(
        (
            dict(ev, t=max(0.0, min(float(dur_sec), float(ev.get("t", 0.0)))))
            for ev in (events or [])
        ),
        key=lambda e: e["t"],
    )
    out = []
    if not cleaned or cleaned[0]["t"] > 0.35:
        out.append({"t": 0.05, "type": "note", "freq": notes[0], "dur": 0.28, "gain": 0.18, "pan": 0.5})
    prev_t = 0.0
    note_i = 1 if out else 0
    threshold = float(max_gap_sec) + 0.2
    step = 1.75

    for ev in cleaned:
        t_cur = ev["t"]
        while (t_cur - prev_t) > threshold:
            prev_t = round(prev_t + step, 3)
            if prev_t >= t_cur - 0.15:
                break
            out.append({"t": prev_t, "type": "note", "freq": notes[note_i % len(notes)], "dur": 0.26, "gain": 0.13, "pan": 0.5})
            note_i += 1
        out.append(ev)
        prev_t = max(prev_t, t_cur)

    while (float(dur_sec) - prev_t) > threshold:
        prev_t = round(prev_t + step, 3)
        if prev_t >= float(dur_sec):
            break
        out.append({"t": prev_t, "type": "note", "freq": notes[note_i % len(notes)], "dur": 0.26, "gain": 0.13, "pan": 0.5})
        note_i += 1

    out.sort(key=lambda e: e["t"])
    return out


def enforce_polyphony_cap(
    events: list,
    *,
    max_polyphony: int = 7,
    min_note_gap_sec: float = 0.032,
    max_chord_polyphony: int = 8,
) -> list:
    """Apply cooldown gating and hard concurrent-voice cap (<= 7 notes / <= 8 total voices) to prevent muddy overlap."""
    ordered = sorted(
        (dict(ev, t=max(0.0, float(ev.get("t", 0.0)))) for ev in (events or [])),
        key=lambda e: (e["t"], 0 if str(e.get("type", "note")) in ("chord", "shatter", "bass") else 1),
    )
    active_ends: list[float] = []
    last_note_t = -999.0
    last_priority_t = -999.0
    kept: list[dict] = []

    for ev in ordered:
        t0 = float(ev["t"])
        etype = str(ev.get("type", "note")).lower()
        dur = max(0.08, min(0.65, float(ev.get("dur", 0.24 if etype in ("note", "tick") else 0.52))))
        active_ends = [end_t for end_t in active_ends if end_t > t0]

        is_priority = etype in ("chord", "shatter", "bass")
        if is_priority:
            if (t0 - last_priority_t) < 0.085 and etype != "bass":
                continue
            if len(active_ends) >= max_chord_polyphony:
                continue
            last_priority_t = t0
        else:
            if (t0 - last_note_t) < min_note_gap_sec:
                continue
            if len(active_ends) >= max_polyphony:
                continue
            last_note_t = t0

        ev["dur"] = dur
        ev["active_voices"] = len(active_ends) + 1
        active_ends.append(t0 + dur)
        kept.append(ev)

    return kept


def synthesize_audio_from_events(events: list, dur_sec: float, out_wav: Path):
    """Synthesize lush 44.1 kHz stereo pentatonic marimba/kalimba + piano chord ASMR audio with polyphony cap."""
    n = int((float(dur_sec) + 0.35) * SR)
    buf_l = np.zeros(n, dtype=np.float32)
    buf_r = np.zeros(n, dtype=np.float32)
    two_pi = 2.0 * math.pi

    # Ultra-subtle warm Cmaj9 stereo pad bed (~-33 dBFS) so clip stays rich & free of digital dead air
    t_all = np.arange(n, dtype=np.float32) / float(SR)
    lfo = 0.72 + 0.28 * np.sin(two_pi * 0.22 * t_all)
    pad_env = np.minimum(1.0, t_all / 0.12)
    pad_l = (0.011 * np.sin(two_pi * 130.81 * t_all) + 0.007 * np.sin(two_pi * 196.00 * t_all) + 0.004 * np.sin(two_pi * 293.66 * t_all)) * lfo * pad_env
    pad_r = (0.011 * np.sin(two_pi * 130.81 * t_all) + 0.007 * np.sin(two_pi * 196.00 * t_all + 0.6) + 0.004 * np.sin(two_pi * 329.63 * t_all)) * lfo * pad_env
    buf_l += pad_l
    buf_r += pad_r

    continuous = ensure_continuous_sfx_events(events, float(dur_sec), max_gap_sec=2.0)
    capped = enforce_polyphony_cap(continuous, max_polyphony=7, min_note_gap_sec=0.035, max_chord_polyphony=8)

    for ev in capped:
        t0 = max(0.0, min(float(dur_sec), float(ev.get("t", 0.0))))
        etype = str(ev.get("type", "note")).lower()
        voices = max(1, int(ev.get("active_voices", 1)))
        poly_scale = 1.0 / math.sqrt(voices)
        base_gain = max(0.04, min(0.42, float(ev.get("gain", 0.22)))) * poly_scale
        pan = max(0.18, min(0.82, float(ev.get("pan", 0.5))))
        gain_l = math.cos(pan * math.pi * 0.5) * 1.15
        gain_r = math.sin(pan * math.pi * 0.5) * 1.15
        s0 = int(t0 * SR)
        if s0 >= n:
            continue

        if etype == "bass":
            cnt = min(int(0.32 * SR), n - s0)
            tt = np.arange(cnt, dtype=np.float32) / float(SR)
            freq_sweep = 118.0 * np.exp(-tt * 9.0) + 46.0
            phase = two_pi * np.cumsum(freq_sweep) / float(SR)
            sig = np.sin(phase) * np.exp(-tt * 10.0) * base_gain * 1.15
            buf_l[s0:s0 + cnt] += sig * 0.9
            buf_r[s0:s0 + cnt] += sig * 0.9
        elif etype in ("chord", "shatter"):
            root = quantize_pentatonic_freq(float(ev.get("freq", 523.25)))
            chord_freqs = (root, quantize_pentatonic_freq(root * 1.5), quantize_pentatonic_freq(root * 2.0))
            cnt = min(int(0.58 * SR), n - s0)
            tt = np.arange(cnt, dtype=np.float32) / float(SR)
            sig = np.zeros(cnt, dtype=np.float32)
            for ci, cf in enumerate(chord_freqs):
                d_off = int(ci * 0.022 * SR)
                if d_off >= cnt:
                    continue
                sub_t = tt[: cnt - d_off]
                att = np.minimum(1.0, sub_t / 0.006)
                dec = np.exp(-sub_t * (5.2 + ci * 1.1))
                voice = (
                    0.70 * np.sin(two_pi * cf * sub_t)
                    + 0.22 * np.sin(two_pi * cf * 2.0 * sub_t) * np.exp(-sub_t * 14.0)
                    + 0.08 * np.sin(two_pi * cf * 3.0 * sub_t) * np.exp(-sub_t * 24.0)
                ) * att * dec * (0.68 / (1.0 + ci * 0.22))
                sig[d_off:] += voice
            sig *= base_gain
            buf_l[s0:s0 + cnt] += sig * gain_l
            buf_r[s0:s0 + cnt] += sig * gain_r
        else:
            # Warm wooden Marimba / Kalimba bounce note
            freq = quantize_pentatonic_freq(float(ev.get("freq", 523.25)))
            dur = max(0.10, min(0.42, float(ev.get("dur", 0.24))))
            cnt = min(int(dur * SR), n - s0)
            tt = np.arange(cnt, dtype=np.float32) / float(SR)
            att = np.minimum(1.0, tt / 0.004)
            dec = np.exp(-tt * 11.5)
            mallet = 0.16 * np.sin(two_pi * min(4200.0, freq * 4.0) * tt) * np.exp(-tt * 55.0)
            body = 0.78 * np.sin(two_pi * freq * tt) + 0.18 * np.sin(two_pi * freq * 2.0 * tt) * np.exp(-tt * 18.0)
            sig = (body + mallet) * att * dec * base_gain
            buf_l[s0:s0 + cnt] += sig * gain_l
            buf_r[s0:s0 + cnt] += sig * gain_r

    # Smooth soft saturation + stereo 16-bit PCM output
    out_l = np.tanh(buf_l * 1.15) * 0.92
    out_r = np.tanh(buf_r * 1.15) * 0.92
    stereo = np.empty(n * 2, dtype=np.int16)
    stereo[0::2] = np.clip(out_l * 32767.0, -32767, 32767).astype(np.int16)
    stereo[1::2] = np.clip(out_r * 32767.0, -32767, 32767).astype(np.int16)

    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(stereo.tobytes())


def write_gh_env_multiline(k: str, v: str):
    gh_env = os.getenv("GITHUB_ENV")
    if gh_env:
        with open(gh_env, "a", encoding="utf-8") as f:
            f.write(f"{k}<<__GH_EOF__\n{v}\n__GH_EOF__\n")


def _validate_debug_telemetry(dbg: dict | None) -> tuple[bool, str]:
    if not isinstance(dbg, dict):
        return True, ""
    hud_v = int(dbg.get("hudViolations") or 0)
    wall_v = int(dbg.get("wallViolations") or 0)
    floor_v = int(dbg.get("floorViolations") or 0)
    if hud_v > 0:
        return False, f"Boundary check failed: {hud_v} HUD overlap violation(s)"
    if wall_v > 0:
        return False, f"Boundary check failed: {wall_v} side-wall leak violation(s)"
    if floor_v > 0:
        return False, f"Boundary check failed: {floor_v} bottom-floor leak violation(s)"
    return True, ""


def test_and_render(js_code: str, hook_title: str, seed_val: int, tmp_dir: Path, raw_mp4: Path):
    html_text = (
        HTML_SHELL
        .replace("__W__", str(W))
        .replace("__H__", str(H))
        .replace("__GAME_JS__", js_code)
    )
    html_file = tmp_dir / "game.html"
    html_file.write_text(html_text, encoding="utf-8")

    total_frames = DURATION_SEC * FPS
    dt = 1.0 / FPS
    dar_str = "16/9" if W >= H else "9/16"

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
        page.goto(html_file.resolve().as_uri(), wait_until="load")

        boot = page.evaluate("([s, d, h]) => window.__BOOT__(s, d, h)", [seed_val, DURATION_SEC, hook_title])
        if not boot.get("ok"):
            err = boot.get("err", "initGame failed")
            browser.close()
            return False, f"Boot error: {err}", []

        warmup_frames = max(60, FPS * 2)
        sample_idxs = {0, warmup_frames // 3, (warmup_frames * 2) // 3, warmup_frames - 1}
        max_jpeg_size = 0
        sample_jpegs: list[bytes] = []
        for tf in range(warmup_frames):
            res = page.evaluate("([t, dt, idx]) => window.__FRAME__(t, dt, idx)", [tf * dt, dt, tf])
            if not isinstance(res, str) or res.startswith("ERR:") or not res.startswith("data:image/jpeg;base64,"):
                browser.close()
                return False, f"Frame {tf} error: {str(res)[:240]}", []
            b64_part = res.split(",", 1)[1]
            max_jpeg_size = max(max_jpeg_size, len(b64_part))
            if tf in sample_idxs:
                sample_jpegs.append(base64.b64decode(b64_part))

        if max_jpeg_size < 4000:
            browser.close()
            return False, "Canvas appears blank (JPEG output too small)", []

        active_ok, active_reason = _check_physics_frames_active(sample_jpegs, expected_size=(W, H))
        if not active_ok:
            browser.close()
            return False, active_reason, []

        dbg_warm = page.evaluate("() => window.__GET_DEBUG__()")
        dbg_ok, dbg_reason = _validate_debug_telemetry(dbg_warm)
        if not dbg_ok:
            browser.close()
            return False, dbg_reason, []

        page.evaluate("([s, d, h]) => window.__BOOT__(s, d, h)", [seed_val, DURATION_SEC, hook_title])
        ff_cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-f", "image2pipe", "-vcodec", "mjpeg", "-r", str(FPS),
            "-i", "-",
            "-vf", f"scale={W}:{H}:in_range=full:out_range=tv,format=yuv420p,setsar=1,setdar={dar_str}",
            "-map_metadata", "-1",
            "-c:v", "libx264", "-preset", "fast", "-crf", "21",
            "-color_range", "tv", "-colorspace", "bt709",
            "-color_primaries", "bt709", "-color_trc", "bt709",
            "-maxrate", "6M", "-bufsize", "12M",
            "-pix_fmt", "yuv420p",
            str(raw_mp4),
        ]
        proc = subprocess.Popen(ff_cmd, stdin=subprocess.PIPE)
        try:
            for fr in range(total_frames):
                res = page.evaluate("([t, dt, idx]) => window.__FRAME__(t, dt, idx)", [fr * dt, dt, fr])
                if not isinstance(res, str) or not res.startswith("data:image/jpeg;base64,"):
                    proc.stdin.close()
                    proc.wait()
                    browser.close()
                    return False, f"Runtime error at frame {fr}: {str(res)[:240]}", []
                proc.stdin.write(base64.b64decode(res.split(",", 1)[1]))
                if (fr + 1) % (FPS * 5) == 0 or (fr + 1) == total_frames:
                    print(f"🎞️ Rendered {fr + 1}/{total_frames} frames ({(fr + 1) / FPS:.0f}s)...", flush=True)
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            rc = proc.wait()

        dbg_final = page.evaluate("() => window.__GET_DEBUG__()")
        events = page.evaluate("() => window.__SFX_EVENTS__ || []")
        browser.close()
        if rc != 0 or not raw_mp4.exists():
            return False, f"FFmpeg encode error (rc={rc})", []
        if isinstance(dbg_final, dict):
            print(
                f"📐 [Physics Telemetry] template={dbg_final.get('template')} "
                f"hudV={dbg_final.get('hudViolations')} wallV={dbg_final.get('wallViolations')} "
                f"floorV={dbg_final.get('floorViolations')} activeMax={dbg_final.get('maxActiveBallsObserved')} "
                f"totalBalls={dbg_final.get('totalBalls')} score={dbg_final.get('score')} "
                f"slotHits={dbg_final.get('slotHits')} maxSp={dbg_final.get('maxSpeedObserved')}/{dbg_final.get('maxSpeedLimit')}",
                flush=True,
            )
            f_ok, f_reason = _validate_debug_telemetry(dbg_final)
            if not f_ok:
                return False, f_reason, []
        return True, "", events


def resolve_arcade_game_mode(
    game_mode_env: str = "random",
    game_style_env: str = "",
    seed: int | None = None,
) -> str:
    """Resolve explicit game_mode or map legacy game_style / random to the 3 active high-clarity themes."""
    gm = str(game_mode_env or "").strip().lower()
    if gm in ARCADE_GAME_MODES:
        return gm
    if gm == "escaping_rings_timer":
        return "ring_escape"
    if gm in ("ramp_rank_drop", "mega_rings_rainbow"):
        # Retired from active rotation -> route to instant-comprehension high-clarity mode
        return "exp_wall_race"
    gs = str(game_style_env or "").strip().upper()
    if "BOUNCING_RING" in gs:
        return "ring_escape"
    if "BATTLE_ARENA" in gs:
        return "growing_ball_duel"
    if "SCALE_SIMULATION" in gs or "MULTIPLY_DROP" in gs:
        return "exp_wall_race"
    rng = random.Random(int(seed) if seed is not None else int(time.time()))
    return rng.choice(ARCADE_GAME_MODES)


def search_climax_seed(
    game_mode: str,
    *,
    fps: int = 60,
    seed_base: int | None = None,
    max_attempts: int = 64,
    width: int = 1080,
    height: int = 1920,
) -> dict:
    """Run headless Node simulation to select a deterministic climax seed ending in 22-34s."""
    sim_script = ARCADE_ENGINE_DIR / "headless_sim.mjs"
    if not sim_script.is_file():
        raise FileNotFoundError(f"Missing headless simulator: {sim_script}")
    eff_base = int(seed_base if seed_base is not None else (int(time.time()) % 900000 + 1000))
    cmd = [
        "node",
        str(sim_script),
        "--mode", str(game_mode),
        "--fps", str(int(fps)),
        "--seed-base", str(eff_base),
        "--max-attempts", str(int(max_attempts)),
        "--width", str(int(width)),
        "--height", str(int(height)),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if res.returncode != 0 or not res.stdout.strip():
        raise RuntimeError(f"headless_sim failed (rc={res.returncode}): {(res.stderr or res.stdout)[:300]}")
    plan = json.loads(res.stdout.strip().splitlines()[-1])
    dur = float(plan.get("durationSec") or 0.0)
    if not (22.0 <= dur <= 34.0):
        raise RuntimeError(f"Climax duration out of bounds for {game_mode}: {dur:.2f}s (expected 22-34s)")
    if not plan.get("ok"):
        raise RuntimeError(f"No strict climax seed found for {game_mode}: {plan.get('telemetry')}")
    return plan


def load_mode08_watermark_payload(watermarks_dir: Path | str | None = None) -> dict:
    """Load Mode 08 watermark config & auto-trimmed 08.png data URI from assets/watermarks/."""
    try:
        import shared_media_core as _smc

        return _smc.build_engine_watermark_payload(
            "08",
            watermarks_dir=watermarks_dir,
            include_opacity_in_png=False,
        )
    except Exception as ex:
        print(f"⚠️ [Mode 08 Watermark] fallback to @wureqphysics badge: {ex}", flush=True)
        return {
            "mode": "08",
            "handle": "@wureqphysics",
            "style": "dvd_bounce",
            "aspect": "9:16",
            "opacity": 0.42,
            "scale_width": 300,
            "speed_px_s": 96.0,
            "shadow": True,
            "has_logo": False,
            "kind": "text_fallback",
            "logo_data_uri": "",
            "logo_width": 0,
            "logo_height": 0,
        }


def render_arcade_mode(
    game_mode: str,
    *,
    out_mp4: Path,
    tmp_dir: Path,
    seed_base: int | None = None,
    fps: int | None = None,
    width: int = 1080,
    height: int = 1920,
    keys: list[str] | None = None,
    watermarks_dir: Path | str | None = None,
) -> dict:
    """Headless seed-search -> Playwright Canvas2D frame-stepping -> 48kHz harmonic WAV -> H.264 MP4."""
    eff_fps = int(fps if fps is not None else FPS)
    eff_w = int(width)
    eff_h = int(height)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    raw_mp4 = tmp_dir / "video_only.mp4"
    events_json = tmp_dir / "events.json"
    wav_file = tmp_dir / "audio_48k.wav"

    plan = search_climax_seed(
        game_mode,
        fps=eff_fps,
        seed_base=seed_base,
        max_attempts=64,
        width=eff_w,
        height=eff_h,
    )
    seed_val = int(plan["seed"])
    params = plan.get("params") or {}
    dur_sec = float(plan["durationSec"])
    total_frames = max(1, int(round(dur_sec * eff_fps)))
    dt = 1.0 / float(eff_fps)
    dar_str = "16/9" if eff_w >= eff_h else "9/16"

    print(
        f"🎯 [Mode 08 Climax Seed] mode={game_mode} seed={seed_val} attempts={plan.get('searchAttempts')} "
        f"dur={dur_sec:.2f}s climax={plan.get('climaxTime')}s | {plan.get('summary')}",
        flush=True,
    )

    html_file = ARCADE_ENGINE_DIR / "index.html"
    if not html_file.is_file():
        raise FileNotFoundError(f"Missing arcade engine HTML: {html_file}")

    sample_idxs = {
        min(total_frames - 1, max(0, int(eff_fps * 1.0))),
        min(total_frames - 1, max(0, int(total_frames * 0.28))),
        min(total_frames - 1, max(0, int(total_frames * 0.62))),
        max(0, total_frames - 2),
    }
    sample_jpegs: list[bytes] = []

    wm_payload = load_mode08_watermark_payload(watermarks_dir=watermarks_dir)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        page = browser.new_page(viewport={"width": eff_w, "height": eff_h}, device_scale_factor=1)
        page.goto(html_file.resolve().as_uri(), wait_until="load")
        page.evaluate("() => (document.fonts && document.fonts.ready) ? document.fonts.ready.then(() => true) : true")
        boot = page.evaluate(
            "(cfg) => window.initArcade(cfg)",
            {
                "mode": game_mode,
                "seed": seed_val,
                "width": eff_w,
                "height": eff_h,
                "fps": eff_fps,
                "params": params,
                "watermark": wm_payload,
            },
        )
        if not boot or not boot.get("ok"):
            browser.close()
            raise RuntimeError(f"Arcade initArcade failed: {boot}")
        if wm_payload.get("has_logo"):
            page.evaluate("() => window.waitWatermarkReady ? window.waitWatermarkReady() : false")

        ff_cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-f", "image2pipe", "-vcodec", "mjpeg", "-r", str(eff_fps),
            "-i", "-",
            "-vf", f"scale={eff_w}:{eff_h}:in_range=full:out_range=tv,format=yuv420p,setsar=1,setdar={dar_str}",
            "-map_metadata", "-1",
            "-c:v", "libx264", "-preset", "fast", "-crf", "20",
            "-color_range", "tv", "-colorspace", "bt709",
            "-color_primaries", "bt709", "-color_trc", "bt709",
            "-maxrate", "8M", "-bufsize", "16M",
            "-pix_fmt", "yuv420p",
            str(raw_mp4),
        ]
        proc = subprocess.Popen(ff_cmd, stdin=subprocess.PIPE)
        try:
            for fr in range(total_frames):
                step_info = page.evaluate("(d) => window.stepFrame(d)", dt)
                b64_url = page.evaluate("(q) => window.captureFrame(q)", 0.92)
                if not isinstance(b64_url, str) or not b64_url.startswith("data:image/jpeg;base64,"):
                    raise RuntimeError(f"Frame {fr} capture failed: {str(b64_url)[:180]}")
                jb = base64.b64decode(b64_url.split(",", 1)[1])
                proc.stdin.write(jb)
                if fr in sample_idxs:
                    sample_jpegs.append(jb)
                if (fr + 1) % (eff_fps * 5) == 0 or (fr + 1) == total_frames:
                    print(f"🎞️ Rendered {fr + 1}/{total_frames} frames ({(fr + 1) / eff_fps:.1f}s)...", flush=True)
                if step_info and step_info.get("done") and fr + 1 >= int(22.0 * eff_fps):
                    break
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            rc = proc.wait()

        events = page.evaluate("() => window.getEvents() || []")
        dbg_final = page.evaluate("() => window.getDebugState() || {}")
        browser.close()

    if rc != 0 or not raw_mp4.is_file():
        raise RuntimeError(f"FFmpeg encode error (rc={rc})")

    active_ok, active_reason = _check_physics_frames_active(sample_jpegs, expected_size=(eff_w, eff_h))
    if not active_ok:
        raise RuntimeError(f"Rendered frame check failed: {active_reason}")

    dbg_ok, dbg_reason = _validate_debug_telemetry(dbg_final)
    if not dbg_ok:
        raise RuntimeError(dbg_reason)

    rendered_texts = [str(x) for x in (dbg_final.get("texts") or [])]
    if "@wureqphysics" not in rendered_texts:
        raise RuntimeError("Missing @wureqphysics channel watermark in rendered frames")
    thai_hit = [t for t in rendered_texts if THAI_CHAR_RE.search(t)]
    if thai_hit:
        raise RuntimeError(f"Thai characters leaked into Mode 08 UI: {thai_hit[:3]}")

    # Persist real physics events.json and synthesize 48kHz stereo harmonic WAV
    events_json.write_text(json.dumps(events, ensure_ascii=False), encoding="utf-8")
    actual_dur = float(dbg_final.get("durationSec") or dur_sec)

    arcade_dir_str = str(ARCADE_ENGINE_DIR)
    if arcade_dir_str not in sys.path:
        sys.path.insert(0, arcade_dir_str)
    import audio_synth  # noqa: E402

    print(
        f"🔊 Synthesizing 48kHz stereo harmonic ASMR audio from {len(events)} real physics events...",
        flush=True,
    )
    synth_info = audio_synth.synthesize_arcade_wav(
        events,
        actual_dur,
        wav_file,
        sample_rate=48000,
        mode=game_mode,
        max_polyphony=8,
    )
    print(
        f"🎹 [Audio Synth] {synth_info['sample_rate']}Hz stereo | "
        f"synth={synth_info['synthesized_events']}/{synth_info['raw_events']} | "
        f"maxPoly={synth_info['max_polyphony']}",
        flush=True,
    )

    mux = subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(raw_mp4),
            "-i", str(wav_file),
            "-c:v", "copy",
            "-c:a", "aac", "-ar", "48000", "-b:a", "192k",
            "-shortest", "-movflags", "+faststart",
            str(out_mp4),
        ],
        capture_output=True, text=True, timeout=120,
    )
    if mux.returncode != 0 or not out_mp4.is_file():
        raise RuntimeError(f"Audio mux failed: {mux.stderr}")

    title = enforce_english_only(dbg_final.get("title") or plan.get("title"), "Neon Physics ASMR Simulation")
    caption = ensure_english_hashtags(dbg_final.get("caption") or plan.get("caption") or "")
    context_txt = (
        f"Mode: {game_mode}\n"
        f"Title: {title}\n"
        f"Summary: {enforce_english_only(dbg_final.get('summary') or plan.get('summary'), title)}\n"
        f"Duration: {actual_dur:.2f}s\n"
        f"Watermark: @wureqphysics\n"
        "Language: 100% English Short-form (YouTube Shorts + TikTok + Facebook Reels)\n"
        "Required hashtags: #oddlysatisfying #physics #asmr #simulation #shorts\n"
    )
    ctx_path = Path("/tmp") / f"mode08_context_{seed_val}.txt"
    ctx_path.write_text(context_txt, encoding="utf-8")

    return {
        "video_path": str(out_mp4),
        "events_count": len(events),
        "synth_info": synth_info,
        "seed": seed_val,
        "game_mode": game_mode,
        "duration_sec": actual_dur,
        "climax_time": dbg_final.get("climaxTime"),
        "title": title,
        "caption": caption,
        "summary": dbg_final.get("summary") or plan.get("summary"),
        "context_path": str(ctx_path),
        "telemetry": dbg_final,
    }


def main():
    keys = [k.strip() for k in RAW_KEYS.split(",") if k.strip()]
    seed_val = int(time.time()) % 900000 + 1000
    tmp_dir = Path("_phys_tmp")
    tmp_dir.mkdir(exist_ok=True)

    explicit_mode = GAME_MODE in ARCADE_GAME_MODES
    use_legacy_custom = bool(PHYSICS_PROMPT) and not explicit_mode

    if not use_legacy_custom:
        chosen_mode = resolve_arcade_game_mode(GAME_MODE, GAME_STYLE, seed=seed_val)
        out_mp4 = Path(f"physics_{chosen_mode}_{seed_val}.mp4")
        print(
            f"🎬 [Mode 08 Canvas2D Arcade] game_mode={chosen_mode} (input={GAME_MODE}) {W}x{H}@{FPS}fps",
            flush=True,
        )
        res = render_arcade_mode(
            chosen_mode,
            out_mp4=out_mp4,
            tmp_dir=tmp_dir,
            seed_base=seed_val,
            fps=FPS,
            width=W,
            height=H,
            keys=keys,
        )
        shutil.rmtree(tmp_dir, ignore_errors=True)
        full_caption = f"{res['title']}\n{res['caption']}"
        write_gh_env_multiline("PHYSICS_MP4", str(out_mp4))
        write_gh_env_multiline("PHYSICS_CAPTION", full_caption)
        write_gh_env_multiline("PHYSICS_TITLE", res["title"])
        write_gh_env_multiline("PHYSICS_GAME_MODE", chosen_mode)
        write_gh_env_multiline("PHYSICS_CONTEXT_FILE", res["context_path"])
        print(
            f"✅ Done! {out_mp4} ({out_mp4.stat().st_size / (1024 * 1024):.1f} MB) "
            f"| Mode: {chosen_mode} | {res['summary']}",
            flush=True,
        )
        return

    # Legacy custom PHYSICS_PROMPT path (only when user supplies custom prompt & game_mode=random)
    rng = random.Random(seed_val)
    raw_mp4 = tmp_dir / "video_only.mp4"
    wav_file = tmp_dir / "audio.wav"

    template = select_studio_template(GAME_STYLE)
    presets = STUDIO_PRESETS.get(template) or STUDIO_PRESETS["MULTIPLY_DROP"]
    preset = rng.choice(presets)

    fb_title = preset["game_title"]
    fb_hook = preset["hook_title"]
    fb_caption = preset["caption"]
    palette_key = preset["palette"]

    game_title = fb_title
    hook_title = fb_hook
    caption = fb_caption
    js_code = build_studio_game_js(template, palette_key)

    if keys:
        base_prompt = build_generation_prompt(PHYSICS_PROMPT, GAME_STYLE)
        gen = call_hydrogen_json(base_prompt, keys, require_js_code=True)
        if gen and gen.get("js_code"):
            game_title = enforce_english_only(gen.get("game_title"), fb_title)
            hook_title = enforce_english_only(gen.get("hook_title"), fb_hook)[:32]
            caption = ensure_english_hashtags(gen.get("caption") or fb_caption)
            cand_js = str(gen["js_code"]).strip()
            if not THAI_CHAR_RE.search(cand_js):
                js_code = cand_js
            else:
                print("⚠️ Custom JS contained Thai characters -> keeping Studio Neon engine", flush=True)

    ok, err, events = test_and_render(js_code, hook_title, seed_val, tmp_dir, raw_mp4)
    if not ok:
        print(f"⚠️ Switching to verified Canvas2D Arcade fallback (reason: {err})", flush=True)
        chosen_mode = resolve_arcade_game_mode("random", GAME_STYLE, seed=seed_val)
        out_mp4 = Path(f"physics_{chosen_mode}_{seed_val}.mp4")
        res = render_arcade_mode(chosen_mode, out_mp4=out_mp4, tmp_dir=tmp_dir, seed_base=seed_val, fps=FPS, width=W, height=H)
        shutil.rmtree(tmp_dir, ignore_errors=True)
        write_gh_env_multiline("PHYSICS_MP4", str(out_mp4))
        write_gh_env_multiline("PHYSICS_CAPTION", f"{res['title']}\n{res['caption']}")
        write_gh_env_multiline("PHYSICS_TITLE", res["title"])
        write_gh_env_multiline("PHYSICS_GAME_MODE", chosen_mode)
        write_gh_env_multiline("PHYSICS_CONTEXT_FILE", res["context_path"])
        return

    synthesize_audio_from_events(events, DURATION_SEC, wav_file)
    out_mp4 = Path(f"physics_hydrogen_{seed_val}.mp4")
    mux = subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(raw_mp4), "-i", str(wav_file),
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
            "-shortest", "-movflags", "+faststart",
            str(out_mp4),
        ],
        capture_output=True, text=True, timeout=120,
    )
    assert mux.returncode == 0 and out_mp4.exists(), f"❌ Mux audio failed: {mux.stderr}"
    shutil.rmtree(tmp_dir, ignore_errors=True)

    full_caption = f"{game_title}\n{ensure_english_hashtags(caption)}"
    write_gh_env_multiline("PHYSICS_MP4", str(out_mp4))
    write_gh_env_multiline("PHYSICS_CAPTION", full_caption)
    write_gh_env_multiline("PHYSICS_TITLE", game_title)
    print(f"✅ Done! {out_mp4} ({out_mp4.stat().st_size / (1024*1024):.1f} MB) | Title: {game_title}", flush=True)


if __name__ == "__main__":
    main()
