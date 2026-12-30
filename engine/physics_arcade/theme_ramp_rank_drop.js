/* Theme 4: ramp_rank_drop — "CAN IT REACH +∞ AURA?" ramp + rainbow spike funnel + 10 ranks + SLOW-MO */
(function (root) {
  "use strict";

  var Core = root.PhysicsArcadeCore || (typeof require === "function" ? require("./core.js") : null);

  var RANKS = [
    { name: "NPC", color: "#94a3b8" },
    { name: "COOKED", color: "#fb7185" },
    { name: "MID", color: "#fb923c" },
    { name: "LOCKED IN", color: "#facc15" },
    { name: "SIGMA", color: "#a3e635" },
    { name: "AURA FARMER", color: "#34d399" },
    { name: "RIZZ GOD", color: "#22d3ee" },
    { name: "GOATED", color: "#60a5fa" },
    { name: "FINAL BOSS", color: "#c084fc" },
    { name: "+∞ AURA", color: "#fde047" },
  ];

  function createRampRankDropTheme(rt, params) {
    var p = params || {};
    var W = rt.width;
    var H = rt.height;
    var cx = W * 0.5;
    var HOLD_SEC = Number(p.holdSec || 3.2);
    var TARGET_ATTEMPT = Math.max(10, Math.min(15, Number(p.targetAttempt || (10 + (rt.seed % 6)))));

    var shaftTop = 490;
    var shaftBot = 1790;
    var shaftH = shaftBot - shaftTop;
    var tierH = shaftH / RANKS.length; // ~130px per rank tier
    var shaftHalfW = 340;

    // Build deterministic per-attempt max tier plan so tension climbs naturally with NEW BEST bursts
    // and reaches +∞ AURA strictly on Attempt N (10..15)
    var attemptTargets = [];
    var curBestPlan = -1;
    var milestones = [1, 3, 5, 7, 8];
    var mPtr = 0;
    for (var ai = 1; ai < TARGET_ATTEMPT; ai++) {
      var remainAtt = TARGET_ATTEMPT - ai;
      var tTier;
      if (mPtr < milestones.length && (ai === 1 || ai === 3 || ai === 5 || ai === 7 || ai === TARGET_ATTEMPT - 2 || remainAtt <= milestones.length - mPtr)) {
        tTier = milestones[mPtr++];
      } else {
        var lo = Math.max(0, curBestPlan - 2);
        var hi = Math.max(lo, curBestPlan);
        tTier = lo + Math.floor(rt.physRng() * (hi - lo + 1));
      }
      tTier = Math.min(8, Math.max(0, tTier));
      if (tTier > curBestPlan) curBestPlan = tTier;
      attemptTargets.push(tTier);
    }
    attemptTargets.push(9); // Final attempt reaches +∞ AURA!

    // Build rainbow spike/pin funnel layout inside each tier
    var pegs = [];
    for (var ti = 0; ti < RANKS.length; ti++) {
      var rowY0 = shaftTop + ti * tierH;
      var countInRow = ti % 2 === 0 ? 4 : 3;
      var margin = 78 + ti * 8;
      var usableW = (shaftHalfW * 2) - margin * 2;
      for (var pi = 0; pi < countInRow; pi++) {
        var px = cx - usableW * 0.5 + (countInRow === 1 ? usableW * 0.5 : (pi / (countInRow - 1)) * usableW);
        var py = rowY0 + tierH * 0.52 + ((pi % 2) * 14 - 7);
        pegs.push({
          x: px,
          y: py,
          r: 13,
          tier: ti,
          color: Core.hslToHex(((ti * 36) + pi * 20) % 360, 96, 62),
          flash: 0,
        });
      }
    }

    var stars = Core.createStarfield(rt.fxRng, 110, W, H, ["#c4b5fd", "#67e8f9", "#fde047", "#f472b6", "#ffffff"]);

    var tReal = 0;
    var attempt = 1;
    var bestTier = -1;
    var bestPct = 0;
    var newBestCount = 0;
    var newBestBannerT = 0;
    var newBestLabel = "";
    var slowMoTriggered = false;
    var slowMoActive = false;
    var phase = "playing"; // playing | resetting | won
    var resetTimer = 0;
    var holdTimer = 0;
    var climaxTime = null;
    var lastConfettiT = -1;
    var endChordStep = 0;
    var totalBounces = 0;

    var ball = {
      x: 135,
      y: 410,
      vx: 360,
      vy: 40,
      r: 18,
      onRamp: true,
      rampU: 0,
      trailPts: [],
      curTier: 0,
      targetTier: attemptTargets[0],
      hue: 180,
      color: "#22d3ee",
      highestThisRun: 0,
      lastPegT: -1,
    };

    function launchAttempt(attNum) {
      attempt = attNum;
      ball.onRamp = true;
      ball.rampU = 0;
      ball.x = 128;
      ball.y = 398;
      ball.vx = 380;
      ball.vy = 20;
      ball.trailPts = [];
      ball.curTier = 0;
      ball.highestThisRun = 0;
      ball.targetTier = attemptTargets[Math.min(attNum - 1, attemptTargets.length - 1)];
      ball.lastPegT = -1;
      slowMoActive = false;
      phase = "playing";
    }

    function rampPoint(u) {
      // Smooth curved launch ramp feeding from upper-left into funnel center-top
      var p0x = 120, p0y = 398;
      var p1x = 260, p1y = 515;
      var p2x = cx - 40, p2y = shaftTop + 18;
      var omt = 1 - u;
      return {
        x: omt * omt * p0x + 2 * omt * u * p1x + u * u * p2x,
        y: omt * omt * p0y + 2 * omt * u * p1y + u * u * p2y,
      };
    }

    function tierColor(idx) {
      return (RANKS[Core.clamp(idx, 0, RANKS.length - 1)] || RANKS[0]).color;
    }

    function registerTierProgress(tierIdx) {
      if (tierIdx > ball.highestThisRun) {
        ball.highestThisRun = tierIdx;
        if (tierIdx > bestTier && tierIdx < 9) {
          bestTier = tierIdx;
          bestPct = Math.round(((bestTier + 1) / RANKS.length) * 100);
          newBestCount++;
          newBestBannerT = 1.15;
          newBestLabel = "NEW BEST: " + RANKS[bestTier].name;
          rt.emitEvent({
            t: tReal,
            type: "new_best",
            instrument: "bouncy_synth",
            midi: 67 + bestTier * 2,
            dur: 0.45,
            gain: 0.25,
            pan: 0.5,
          });
          rt.particles.burstSparks(ball.x, ball.y, tierColor(bestTier), 18, 160, 500, 0.5);
        }
      }
    }

    function stepPhysics(dtReal) {
      tReal += dtReal;
      if (newBestBannerT > 0) newBestBannerT = Math.max(0, newBestBannerT - dtReal);

      for (var pIdx = 0; pIdx < pegs.length; pIdx++) {
        if (pegs[pIdx].flash > 0) pegs[pIdx].flash = Math.max(0, pegs[pIdx].flash - dtReal * 5);
      }

      if (phase === "won") {
        holdTimer += dtReal;
        rt.particles.update(dtReal);
        if (holdTimer - lastConfettiT > 0.72 && holdTimer < HOLD_SEC - 0.45) {
          lastConfettiT = holdTimer;
          rt.particles.burstConfetti(cx, shaftBot - 160, ["#fde047", "#22d3ee", "#f472b6", "#34d399", "#c084fc", "#ffffff"], 54, Math.PI * 1.8);
        }
        if (endChordStep < 3 && holdTimer >= 0.45 + endChordStep * 0.75) {
          var mids = [76, 79, 84];
          rt.emitEvent({
            t: tReal,
            type: "celebratory_chord",
            instrument: "bouncy_synth",
            midi: mids[endChordStep],
            dur: 0.9,
            gain: 0.18,
            pan: 0.3 + endChordStep * 0.2,
          });
          endChordStep++;
        }
        return;
      }

      if (phase === "resetting") {
        resetTimer -= dtReal;
        rt.particles.update(dtReal);
        if (resetTimer <= 0) {
          launchAttempt(attempt + 1);
        }
        return;
      }

      // Dramatic SLOW-MO on winning attempt passing FINAL BOSS into +∞ AURA
      var timeScale = 1.0;
      if (ball.targetTier === 9 && !ball.onRamp && ball.y >= shaftTop + 7.75 * tierH) {
        timeScale = 0.36;
        if (!slowMoTriggered) {
          slowMoTriggered = true;
          rt.emitEvent({
            t: tReal,
            type: "pitch_rise",
            instrument: "bouncy_synth",
            midi: 72,
            dur: 1.4,
            gain: 0.26,
            pan: 0.5,
          });
        }
        slowMoActive = true;
      } else {
        slowMoActive = false;
      }

      var simDt = dtReal * timeScale;
      if (ball.onRamp) {
        ball.rampU += simDt * 3.1;
        var rp = rampPoint(Math.min(1, ball.rampU));
        ball.x = rp.x;
        ball.y = rp.y;
        ball.color = "#22d3ee";
        if (ball.rampU >= 1.0) {
          ball.onRamp = false;
          ball.vx = (rt.physRng() - 0.5) * 260;
          ball.vy = 240;
          rt.emitEvent({
            t: tReal,
            type: "bouncy_synth",
            instrument: "bouncy_synth",
            midi: 60,
            dur: 0.18,
            gain: 0.16,
            pan: 0.45,
          });
        }
      } else {
        // Fast satisfying descent speed tuned so 10-15 attempts + SLOW-MO hit 22-34s cleanly
        var sub = 6;
        var sDt = simDt / sub;
        var gravity = ball.targetTier === 9 ? 1020 : 1280;
        for (var s = 0; s < sub; s++) {
          ball.vy += gravity * sDt;
          ball.x += ball.vx * sDt;
          ball.y += ball.vy * sDt;

          // Keep ball inside funnel shaft walls
          var wallL = cx - shaftHalfW;
          var wallR = cx + shaftHalfW;
          if (ball.x - ball.r < wallL) {
            ball.x = wallL + ball.r;
            ball.vx = Math.abs(ball.vx) * 0.85 + 30;
          } else if (ball.x + ball.r > wallR) {
            ball.x = wallR - ball.r;
            ball.vx = -Math.abs(ball.vx) * 0.85 - 30;
          }

          // Peg bounces with rainbow spark bursts & rising bouncy synth notes
          for (var i = 0; i < pegs.length; i++) {
            var pg = pegs[i];
            var dx = ball.x - pg.x;
            var dy = ball.y - pg.y;
            var minD = ball.r + pg.r;
            var d2 = dx * dx + dy * dy;
            if (d2 < minD * minD && d2 > 0.001) {
              var d = Math.sqrt(d2);
              var nx = dx / d;
              var ny = dy / d;
              ball.x = pg.x + nx * (minD + 0.5);
              ball.y = pg.y + ny * (minD + 0.5);
              var vn = ball.vx * nx + ball.vy * ny;
              if (vn < 0) {
                ball.vx -= 1.72 * vn * nx;
                ball.vy -= 1.72 * vn * ny;
                // Add slight horizontal wobble for liveliness while favoring down-shaft motion
                ball.vx += (rt.physRng() - 0.5) * 140;
                ball.vy = Math.max(140, ball.vy);
                pg.flash = 1.0;
                totalBounces++;
                ball.color = pg.color;
                rt.particles.burstSparks(pg.x, pg.y, pg.color, 7, 110, 340, 0.30);
                if (tReal - ball.lastPegT >= 0.065) {
                  ball.lastPegT = tReal;
                  var midi = 60 + pg.tier * 2 + (i % 2 === 0 ? 0 : 4);
                  rt.emitEvent({
                    t: tReal,
                    type: "bouncy_synth",
                    instrument: "bouncy_synth",
                    midi: Math.min(92, midi),
                    dur: 0.22,
                    gain: 0.20,
                    pan: Core.clamp(ball.x / W, 0.15, 0.85),
                  });
                }
              }
            }
          }

          var curTier = Core.clamp(Math.floor((ball.y - shaftTop) / tierH), 0, RANKS.length - 1);
          ball.curTier = curTier;
          registerTierProgress(curTier);

          // Speed cap
          var sp = Math.sqrt(ball.vx * ball.vx + ball.vy * ball.vy) || 1;
          if (sp > 1050) {
            ball.vx = (ball.vx / sp) * 1050;
            ball.vy = (ball.vy / sp) * 1050;
          }
          rt.telemetry.maxSpeedObserved = Math.max(rt.telemetry.maxSpeedObserved, Math.min(sp, 1050));

          // Non-winning attempt cleanly exits into side trap at its planned rank tier
          if (ball.targetTier < 9) {
            var trapY = shaftTop + (ball.targetTier + 0.82) * tierH;
            if (ball.y >= trapY) {
              rt.particles.burstSparks(ball.x, ball.y, "#fb7185", 16, 130, 440, 0.35);
              rt.emitEvent({
                t: tReal,
                type: "bass",
                instrument: "bouncy_synth",
                freq: 140 + ball.targetTier * 18,
                dur: 0.20,
                gain: 0.18,
                pan: 0.5,
              });
              phase = "resetting";
              resetTimer = 0.24;
              break;
            }
          } else if (ball.y >= shaftBot - ball.r - 12) {
            // Reached +∞ AURA!
            bestTier = 9;
            bestPct = 100;
            phase = "won";
            slowMoActive = false;
            climaxTime = tReal;
            lastConfettiT = 0;
            rt.particles.burstConfetti(cx, shaftBot - 100, ["#fde047", "#22d3ee", "#f472b6", "#34d399", "#c084fc", "#ffffff"], 180, Math.PI * 2);
            rt.particles.addShockwave(cx, shaftBot - 55, 40, 520, "#fde047", 12, 0.72);
            rt.particles.addShake(16);
            rt.emitEvent({
              t: tReal,
              type: "celebratory_chord",
              instrument: "bouncy_synth",
              midi: 79,
              dur: 1.35,
              gain: 0.36,
              pan: 0.5,
              meta: { attempt: attempt },
            });
            break;
          }
        }
      }

      ball.trailPts.push({ x: ball.x, y: ball.y, c: ball.color, r: ball.r });
      if (ball.trailPts.length > 28) ball.trailPts.shift();
      rt.particles.update(dtReal);
    }

    function drawFrame(ctx) {
      if (rt.headless || !ctx) {
        rt.trackText("CAN IT REACH +∞ AURA?");
        rt.trackText(Core.WATERMARK_TEXT);
        rt.trackText("ATTEMPT #" + attempt);
        if (bestTier >= 0) rt.trackText("BEST: " + RANKS[bestTier].name);
        if (newBestBannerT > 0) rt.trackText("NEW BEST!");
        if (slowMoActive) rt.trackText("SLOW-MO");
        for (var k = 0; k < RANKS.length; k++) rt.trackText(RANKS[k].name);
        if (phase === "won") rt.trackText("DID YOU GUESS " + attempt + "?");
        return;
      }

      // Cyber neon backdrop
      var bg = ctx.createRadialGradient(cx, shaftBot - 220, 80, cx, H * 0.5, H * 0.85);
      bg.addColorStop(0.0, "#1c1240");
      bg.addColorStop(0.5, "#0b0a1f");
      bg.addColorStop(1.0, "#04040c");
      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, W, H);

      Core.drawStarfield(ctx, stars, tReal);

      var sh = rt.particles.getShake();
      ctx.save();
      ctx.translate(sh.x, sh.y);

      // Subtle slow-mo zoom & vignette glow
      if (slowMoActive) {
        ctx.save();
        ctx.strokeStyle = "rgba(253, 224, 71, 0.55)";
        ctx.lineWidth = 22;
        ctx.strokeRect(11, 11, W - 22, H - 22);
        ctx.restore();
      }

      // Rank tier zones inside funnel shaft
      for (var ti = 0; ti < RANKS.length; ti++) {
        var rInfo = RANKS[ti];
        var ty = shaftTop + ti * tierH;
        var active = ball.curTier === ti && phase === "playing";
        var isAura = ti === 9;

        ctx.save();
        ctx.fillStyle = Core.hexToRgba(rInfo.color, isAura ? 0.22 : (active ? 0.16 : 0.06));
        ctx.fillRect(cx - shaftHalfW, ty, shaftHalfW * 2, tierH - 2);
        ctx.strokeStyle = Core.hexToRgba(rInfo.color, active || isAura ? 0.85 : 0.28);
        ctx.lineWidth = active || isAura ? 3.5 : 1.5;
        ctx.strokeRect(cx - shaftHalfW, ty, shaftHalfW * 2, tierH - 2);
        ctx.restore();

        rt.drawGlowText(ctx, rInfo.name, cx - shaftHalfW + 24, ty + 28, {
          align: "left",
          font: (isAura ? "900 32px " : "800 24px ") + Core.FONT_DISPLAY,
          fill: rInfo.color,
          glow: isAura || active ? rInfo.color : null,
          blur: 14,
          maxWidth: 320,
        });
      }

      // Glowing launch ramp curve
      ctx.save();
      ctx.lineCap = "round";
      ctx.strokeStyle = "#22d3ee";
      ctx.shadowColor = "#22d3ee";
      ctx.shadowBlur = 18;
      ctx.lineWidth = 10;
      ctx.beginPath();
      ctx.moveTo(120, 416);
      ctx.quadraticCurveTo(260, 533, cx - 40, shaftTop + 36);
      ctx.stroke();
      ctx.restore();

      // Rainbow pegs
      for (var pi = 0; pi < pegs.length; pi++) {
        var pg = pegs[pi];
        ctx.save();
        if (pg.flash > 0.1) {
          ctx.shadowColor = "#ffffff";
          ctx.shadowBlur = 22;
        }
        ctx.fillStyle = pg.flash > 0.25 ? "#ffffff" : pg.color;
        ctx.beginPath();
        ctx.arc(pg.x, pg.y, pg.r + pg.flash * 4, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }

      // Offscreen trail
      if (rt.trail) {
        rt.trail.fade(0.14);
        var tc = rt.trail.ctx;
        if (tc && phase === "playing") {
          tc.save();
          tc.globalCompositeOperation = "lighter";
          tc.fillStyle = Core.hexToRgba(ball.color, 0.58);
          tc.beginPath();
          tc.arc(ball.x, ball.y, ball.r * 0.9, 0, Math.PI * 2);
          tc.fill();
          tc.restore();
        }
        rt.trail.composite(ctx, 0.85);
      }

      // Ball trail ribbon
      if (ball.trailPts.length > 1 && phase === "playing") {
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        for (var bi = 0; bi < ball.trailPts.length; bi++) {
          var tp = ball.trailPts[bi];
          var tf = (bi + 1) / ball.trailPts.length;
          ctx.globalAlpha = tf * 0.44;
          ctx.fillStyle = tp.c;
          ctx.beginPath();
          ctx.arc(tp.x, tp.y, tp.r * (0.28 + 0.7 * tf), 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.restore();
      }

      // Hero neon ball
      if (phase === "playing" || (phase === "won" && holdTimer < 1.0)) {
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        ctx.shadowColor = ball.color;
        ctx.shadowBlur = 32;
        ctx.fillStyle = ball.color;
        ctx.beginPath();
        ctx.arc(ball.x, ball.y, ball.r, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();

        ctx.fillStyle = "#ffffff";
        ctx.beginPath();
        ctx.arc(ball.x, ball.y, ball.r * 0.5, 0, Math.PI * 2);
        ctx.fill();
      }

      rt.particles.draw(ctx);
      ctx.restore();

      // Top HUD
      rt.drawWatermark(ctx);
      rt.drawGlowText(ctx, "CAN IT REACH +∞ AURA?", cx, 134, {
        font: "900 58px " + Core.FONT_DISPLAY,
        fill: "#fef08a",
        glow: "#facc15",
        blur: 24,
        maxWidth: 980,
      });

      // Telemetry pills: ATTEMPT # | BEST | % bar
      rt.drawPill(ctx, 48, 206, 300, 82, "rgba(18, 14, 42, 0.86)", "#22d3ee", 24, "#06b6d4", 16);
      rt.drawGlowText(ctx, "ATTEMPT #" + attempt, 198, 248, {
        font: "900 34px " + Core.FONT_DISPLAY,
        fill: "#67e8f9",
        maxWidth: 270,
      });

      var bestName = bestTier >= 0 ? RANKS[bestTier].name : "NONE";
      var bestCol = bestTier >= 0 ? RANKS[bestTier].color : "#94a3b8";
      rt.drawPill(ctx, 372, 206, 660, 82, "rgba(18, 14, 42, 0.86)", bestCol, 24, bestCol, 16);
      rt.drawGlowText(ctx, "BEST: " + bestName + " (" + bestPct + "%)", 702, 248, {
        font: "900 34px " + Core.FONT_DISPLAY,
        fill: bestCol,
        maxWidth: 620,
      });

      // Percent progress bar
      rt.drawPill(ctx, 48, 308, 984, 24, "rgba(255,255,255,0.12)", "rgba(255,255,255,0.28)", 12);
      if (bestPct > 0) {
        var fillW = Math.max(24, (984 * bestPct) / 100);
        rt.drawPill(ctx, 48, 308, fillW, 24, bestCol, null, 12, bestCol, 16);
      }

      if (newBestBannerT > 0 && phase !== "won") {
        var aNB = Core.clamp(newBestBannerT / 0.35, 0, 1);
        ctx.save();
        ctx.globalAlpha = aNB;
        rt.drawPill(ctx, cx - 260, 358, 520, 68, "rgba(113, 63, 18, 0.88)", "#fde047", 34, "#facc15", 26);
        rt.drawGlowText(ctx, "NEW BEST!", cx, 392, {
          font: "900 38px " + Core.FONT_DISPLAY,
          fill: "#fef08a",
          glow: "#facc15",
          blur: 18,
        });
        ctx.restore();
      }

      if (slowMoActive) {
        rt.drawPill(ctx, cx - 190, 360, 380, 74, "rgba(127, 29, 29, 0.86)", "#fde047", 37, "#facc15", 28);
        rt.drawGlowText(ctx, "SLOW-MO", cx, 397, {
          font: "900 44px " + Core.FONT_DISPLAY,
          fill: "#fef08a",
          glow: "#fb7185",
          blur: 20,
        });
      }

      if (phase === "won") {
        var fade = Core.clamp(holdTimer / 0.35, 0, 1);
        ctx.save();
        ctx.globalAlpha = fade;
        rt.drawPill(ctx, cx - 420, H * 0.5 - 165, 840, 330, "rgba(16, 10, 38, 0.92)", "#fde047", 40, "#facc15", 42);
        rt.drawGlowText(ctx, "+∞ AURA!", cx, H * 0.5 - 70, {
          font: "900 88px " + Core.FONT_DISPLAY,
          fill: "#fef08a",
          glow: "#facc15",
          blur: 34,
          maxWidth: 760,
        });
        rt.drawGlowText(ctx, "ATTEMPT #" + attempt, cx, H * 0.5 + 22, {
          font: "800 44px " + Core.FONT_UI,
          fill: "#67e8f9",
          glow: "#22d3ee",
          blur: 18,
        });
        rt.drawGlowText(ctx, "DID YOU GUESS " + attempt + "?", cx, H * 0.5 + 104, {
          font: "900 44px " + Core.FONT_DISPLAY,
          fill: "#ffffff",
          maxWidth: 760,
        });
        ctx.restore();
      }
    }

    return {
      step: function (ctx, dt) {
        stepPhysics(dt);
        rt.updateWatermark(dt);
        drawFrame(ctx);
        var done = (phase === "won" && holdTimer >= HOLD_SEC) || tReal >= 40.0;
        return { t: tReal, done: done, phase: phase };
      },
      getDebugState: function () {
        return {
          mode: "ramp_rank_drop",
          seed: rt.seed,
          phase: phase,
          durationSec: Number(tReal.toFixed(3)),
          climaxTime: climaxTime == null ? null : Number(climaxTime.toFixed(3)),
          winningAttempt: attempt,
          bestTier: bestTier,
          bestRank: bestTier >= 0 ? RANKS[bestTier].name : "NONE",
          newBestCount: newBestCount,
          slowMoTriggered: slowMoTriggered,
          totalBounces: totalBounces,
          hudViolations: rt.telemetry.hudViolations,
          wallViolations: rt.telemetry.wallViolations,
          floorViolations: rt.telemetry.floorViolations,
          maxSpeedObserved: Number(rt.telemetry.maxSpeedObserved.toFixed(2)),
          texts: rt.getTexts(),
          watermark: rt.getWatermarkState(),
          climaxValid: (
            phase === "won" &&
            attempt >= 10 &&
            attempt <= 15 &&
            bestTier === 9 &&
            newBestCount >= 4 &&
            slowMoTriggered &&
            tReal >= 22.0 &&
            tReal <= 34.0 &&
            rt.telemetry.hudViolations === 0
          ),
          summary: "Reached +∞ AURA on Attempt #" + attempt + " (newBests=" + newBestCount + ", slowMo=" + slowMoTriggered + ")",
          title: "Can It Reach +∞ AURA?",
          caption: "Which attempt finally makes it all the way to +∞ AURA? Watch the SLOW-MO finish! Did you guess it?\n#oddlysatisfying #physics #asmr #simulation #shorts",
        };
      },
    };
  }

  Core.registerTheme("ramp_rank_drop", createRampRankDropTheme);
})(typeof globalThis !== "undefined" ? globalThis : this);
