#!/usr/bin/env node
/* Headless deterministic climax seed search for Mode 08 Physics Arcade themes. */
"use strict";

import { createRequire } from "module";
const require = createRequire(import.meta.url);

const Core = require("./core.js");
require("./theme_escaping_rings.js");
require("./theme_mega_rings.js");
require("./theme_exp_wall_race.js");
require("./theme_growing_ball_duel.js");

function parseArgs(argv) {
  const out = {
    mode: "ring_escape",
    fps: 60,
    seedBase: 42001,
    maxAttempts: 64,
    width: 1080,
    height: 1920,
  };
  for (let i = 2; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--mode" && argv[i + 1]) out.mode = argv[++i];
    else if (a === "--fps" && argv[i + 1]) out.fps = Number(argv[++i]) || 60;
    else if (a === "--seed-base" && argv[i + 1]) out.seedBase = Number(argv[++i]) || 42001;
    else if (a === "--max-attempts" && argv[i + 1]) out.maxAttempts = Number(argv[++i]) || 64;
    else if (a === "--width" && argv[i + 1]) out.width = Number(argv[++i]) || 1080;
    else if (a === "--height" && argv[i + 1]) out.height = Number(argv[++i]) || 1920;
  }
  return out;
}

function buildParamCandidates(mode, attemptIdx) {
  if (mode === "ring_escape" || mode === "escaping_rings_timer") {
    const variants = [
      { gapBaseRad: 1.06, spinBase: 1.15, baseSpeed: 740, gravity: 420, holdSec: 3.4 },
      { gapBaseRad: 1.12, spinBase: 1.22, baseSpeed: 780, gravity: 380, holdSec: 3.4 },
      { gapBaseRad: 1.00, spinBase: 1.10, baseSpeed: 760, gravity: 440, holdSec: 3.4 },
      { gapBaseRad: 1.16, spinBase: 1.28, baseSpeed: 800, gravity: 360, holdSec: 3.4 },
    ];
    return variants[attemptIdx % variants.length];
  }
  if (mode === "mega_rings_rainbow") {
    const variants = [
      { spiralTwist: 0.028, gapBaseRad: 0.94, spinSpeed: 0.62, gapGuide: 210, swirlGain: 4.2, baseSpeed: 920, minFinalWait: 2.35, holdSec: 3.2 },
      { spiralTwist: 0.024, gapBaseRad: 0.98, spinSpeed: 0.58, gapGuide: 240, swirlGain: 4.8, baseSpeed: 960, minFinalWait: 2.40, holdSec: 3.2 },
      { spiralTwist: 0.032, gapBaseRad: 1.04, spinSpeed: 0.64, gapGuide: 260, swirlGain: 5.2, baseSpeed: 980, minFinalWait: 2.45, holdSec: 3.2 },
    ];
    return variants[attemptIdx % variants.length];
  }
  if (mode === "exp_wall_race") {
    const variants = [
      { hpScale: 1.0, leftPowerScale: 1.0, rightPowerScale: 1.0, holdSec: 3.2 },
      { hpScale: 1.0, leftPowerScale: 1.04, rightPowerScale: 1.0, holdSec: 3.2 },
      { hpScale: 1.0, leftPowerScale: 0.96, rightPowerScale: 1.0, holdSec: 3.2 },
    ];
    return variants[attemptIdx % variants.length];
  }
  if (mode === "growing_ball_duel") {
    const variants = [
      { growPerWall: 2.15, growPerClash: 4.8, winRadius: 236, gravity: 560, holdSec: 3.2 },
      { growPerWall: 2.35, growPerClash: 5.2, winRadius: 236, gravity: 540, holdSec: 3.2 },
      { growPerWall: 1.95, growPerClash: 4.5, winRadius: 232, gravity: 580, holdSec: 3.2 },
    ];
    return variants[attemptIdx % variants.length];
  }
  return {};
}

function runOnce(mode, seed, params, opts) {
  const rt = Core.createRuntime({
    mode,
    width: opts.width,
    height: opts.height,
    fps: opts.fps,
    seed,
    headless: true,
  });
  const factory = Core.themes[mode];
  if (typeof factory !== "function") {
    throw new Error(`Unknown arcade theme mode: ${mode}`);
  }
  const theme = factory(rt, params);
  const dt = 1 / opts.fps;
  const maxFrames = Math.ceil(40 * opts.fps);
  let last = { t: 0, done: false, phase: "playing" };
  for (let i = 0; i < maxFrames; i++) {
    last = theme.step(null, dt);
    if (last.done) break;
  }
  const dbg = theme.getDebugState();
  return { dbg, eventsCount: rt.events.length, frames: Math.round(dbg.durationSec * opts.fps) };
}

function scoreFallback(dbg, eventsCount) {
  // Used only if strict climaxValid misses on unusual custom inputs
  let sc = 0;
  if (dbg.durationSec >= 22.0 && dbg.durationSec <= 34.0) sc += 50;
  sc -= Math.abs(dbg.durationSec - 27.0);
  if (dbg.phase === "escaped" || dbg.phase === "cleared" || dbg.phase === "finished" || dbg.phase === "won") sc += 40;
  if (dbg.hudViolations === 0) sc += 20;
  if (eventsCount >= 25) sc += 10;
  return sc;
}

function main() {
  const opts = parseArgs(process.argv);
  let best = null;
  let bestScore = -1e9;

  for (let i = 0; i < opts.maxAttempts; i++) {
    const seed = ((opts.seedBase + i * 7919) >>> 0) || 1;
    const params = buildParamCandidates(opts.mode, opts.mode === "ramp_rank_drop" ? (opts.seedBase + i) : i);
    const res = runOnce(opts.mode, seed, params, opts);
    const dbg = res.dbg;
    const okStrict = Boolean(dbg.climaxValid) && res.eventsCount >= 25;
    if (okStrict) {
      best = { seed, params, res, strict: true, attempt: i + 1 };
      break;
    }
    const sc = scoreFallback(dbg, res.eventsCount);
    if (sc > bestScore) {
      bestScore = sc;
      best = { seed, params, res, strict: false, attempt: i + 1 };
    }
  }

  if (!best) {
    process.stdout.write(JSON.stringify({ ok: false, error: "No simulation result produced" }) + "\n");
    process.exit(1);
  }

  const dbg = best.res.dbg;
  const payload = {
    ok: best.strict,
    mode: opts.mode,
    seed: best.seed,
    params: best.params,
    fps: opts.fps,
    width: opts.width,
    height: opts.height,
    searchAttempts: best.attempt,
    durationSec: dbg.durationSec,
    climaxTime: dbg.climaxTime,
    summary: dbg.summary,
    title: dbg.title,
    caption: dbg.caption,
    texts: dbg.texts,
    eventsCount: best.res.eventsCount,
    telemetry: dbg,
  };
  process.stdout.write(JSON.stringify(payload) + "\n");
}

main();
