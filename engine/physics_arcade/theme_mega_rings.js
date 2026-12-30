/* Theme 2: mega_rings_rainbow — "CAN IT ESCAPE?" / 320 Rainbow Rings -> LAST RING: REVERSING GAP -> ALL 320 CLEARED */
(function (root) {
  "use strict";

  var Core = root.PhysicsArcadeCore || (typeof require === "function" ? require("./core.js") : null);

  function createMegaRingsTheme(rt, params) {
    var p = params || {};
    var W = rt.width;
    var H = rt.height;
    var cx = W * 0.5;
    var cy = H * 0.56;
    var hudBottom = 408;
    var RING_COUNT = 320;
    var HOLD_SEC = Number(p.holdSec || 3.2);
    var ballR = 14;
    var baseSpeed = Number(p.baseSpeed || 920);
    var minSpeed = 760;
    var maxSpeed = 1240;
    var gravity = Number(p.gravity || 300);

    var melodyKey = p.melodyKey || Core.MELODY_KEYS[(rt.seed + 1) % Core.MELODY_KEYS.length];
    var melody = Core.MIDI_MELODIES[melodyKey] || Core.MIDI_MELODIES.canon_d;
    var noteIdx = 0;

    var rings = [];
    var rInner = 88;
    var rOuter = 486;
    var spiralStart = rt.physRng() * Math.PI * 2;
    var spiralTwist = Number(p.spiralTwist || 0.028);
    var gapBase = Number(p.gapBaseRad || 0.94);
    for (var i = 0; i < RING_COUNT; i++) {
      var frac = i / (RING_COUNT - 1);
      var hue = (frac * 720) % 360;
      var isFinal = i === RING_COUNT - 1;
      rings.push({
        idx: i,
        r: rInner + frac * (rOuter - rInner),
        thickness: isFinal ? 12 : 2.3,
        gapAngle: Core.normalizeAngle(spiralStart + i * spiralTwist),
        gapWidth: isFinal ? 0.68 : gapBase + frac * 0.22,
        omega: isFinal ? 2.1 : Number(p.spinSpeed || 0.62),
        alive: true,
        color: Core.hslToHex(hue, 98, isFinal ? 62 : 56),
        hue: hue,
        flash: 0,
      });
    }

    var launchAng = spiralStart + 0.08;
    var ball = {
      x: cx + Math.cos(launchAng) * 20,
      y: cy + Math.sin(launchAng) * 20,
      vx: Math.cos(launchAng) * baseSpeed,
      vy: Math.sin(launchAng) * baseSpeed,
      r: ballR,
      hue: 0,
      color: "#ff4df0",
      trailPts: [],
      pulse: 0,
    };

    var stars = Core.createStarfield(rt.fxRng, 120, W, H, ["#c4b5fd", "#67e8f9", "#fde68a", "#f9a8d4", "#ffffff"]);

    var tReal = 0;
    var phase = "playing"; // playing | cleared
    var holdTimer = 0;
    var climaxTime = null;
    var ringsCleared = 0;
    var innerIdx = 0;
    var lastRingActiveTime = 0;
    var reversingGapBounces = 0;
    var reversingGapStart = null;
    var lastNoteTime = -1;
    var lastShatterEmit = -1;
    var totalBounces = 0;
    var lastConfettiT = -1;
    var endChordStep = 0;
    var slowMoActive = false;

    function ringsRemaining() {
      return RING_COUNT - ringsCleared;
    }

    function stepPhysics(dtReal) {
      tReal += dtReal;
      if (phase !== "playing") {
        holdTimer += dtReal;
        rt.particles.update(dtReal);
        if (holdTimer - lastConfettiT > 0.70 && holdTimer < HOLD_SEC - 0.45) {
          lastConfettiT = holdTimer;
          var fireCol = [
            Core.hslToHex((tReal * 120) % 360, 100, 60),
            Core.hslToHex((tReal * 120 + 90) % 360, 100, 60),
            Core.hslToHex((tReal * 120 + 180) % 360, 100, 60),
            "#ffffff",
          ];
          rt.particles.burstConfetti(cx, cy - 60, fireCol, 52, Math.PI * 1.8);
        }
        if (endChordStep < 3 && holdTimer >= 0.45 + endChordStep * 0.75) {
          var chordMidis = [74, 78, 81];
          rt.emitEvent({
            t: tReal,
            type: "celebratory_chord",
            instrument: "kalimba_glock",
            midi: chordMidis[endChordStep],
            dur: 0.85,
            gain: 0.18,
            pan: 0.25 + endChordStep * 0.25,
          });
          endChordStep++;
        }
        return;
      }

      var rem = ringsRemaining();
      var onFinal = rem === 1;
      var timeScale = 1.0;
      if (onFinal) {
        if (reversingGapStart == null) reversingGapStart = tReal;
        lastRingActiveTime += dtReal;
        if (lastRingActiveTime > 2.0) {
          var dx0 = ball.x - cx;
          var dy0 = ball.y - cy;
          var finalRg = rings[RING_COUNT - 1];
          var dGap = Math.abs(Core.angleDiff(Math.atan2(dy0, dx0), finalRg.gapAngle));
          if (dGap < finalRg.gapWidth * 0.9 && Math.sqrt(dx0 * dx0 + dy0 * dy0) > finalRg.r * 0.74) {
            timeScale = 0.55;
            slowMoActive = true;
          }
        }
      }

      var simDt = dtReal * timeScale;
      var subSteps = 8;
      var subDt = simDt / subSteps;

      for (var s = 0; s < subSteps; s++) {
        for (var ri = innerIdx; ri < RING_COUNT; ri++) {
          var rg = rings[ri];
          rg.gapAngle = Core.normalizeAngle(rg.gapAngle + rg.omega * subDt);
          if (rg.flash > 0) rg.flash = Math.max(0, rg.flash - subDt * 5);
        }

        ball.vy += gravity * subDt;
        ball.x += ball.vx * subDt;
        ball.y += ball.vy * subDt;

        var dx = ball.x - cx;
        var dy = ball.y - cy;
        var dist = Math.sqrt(dx * dx + dy * dy) || 0.001;
        var nx = dx / dist;
        var ny = dy / dist;

        // Vortex cascade: keep ball flowing across spiral gaps for rings 0..318, pure bounce on ring 319
        var curRingCheck = rings[innerIdx];
        if (curRingCheck && innerIdx < RING_COUNT - 1 && tReal > 0.35 && dist > curRingCheck.r * 0.85) {
          var angCur = Math.atan2(dy, dx);
          var gapDelta = Core.angleDiff(curRingCheck.gapAngle, angCur);
          // Smooth orbital swirl pulls the ball along the spiral wave naturally
          var swirlForce = gapDelta * Number(p.swirlGain || 4.2);
          ball.vx += -ny * swirlForce * subDt * 180;
          ball.vy += nx * swirlForce * subDt * 180;
        }

        while (innerIdx < RING_COUNT) {
          var cur = rings[innerIdx];
          var hitDist = cur.r - cur.thickness * 0.5 - ball.r;
          if (dist < hitDist) break;

          var hitAng = Math.atan2(dy, dx);
          var diff = Math.abs(Core.angleDiff(hitAng, cur.gapAngle));
          var isLast = innerIdx === RING_COUNT - 1;
          var minFinalWait = Number(p.minFinalWait || 2.35);
          var canEscapeFinal = !isLast || (lastRingActiveTime >= minFinalWait && reversingGapBounces >= 3);
          var gapFactor = isLast ? (canEscapeFinal ? 0.65 : 0.40) : 0.72;

          if (diff <= cur.gapWidth * gapFactor && canEscapeFinal) {
            cur.alive = false;
            innerIdx++;
            ringsCleared++;
            var pan = Core.clamp(ball.x / W, 0.12, 0.88);
            ball.hue = cur.hue;
            ball.color = cur.color;
            ball.pulse = 0.8;

            if (isLast) {
              rt.particles.shatterRing(cx, cy, cur.r, cur.gapAngle - cur.gapWidth * 0.5, cur.gapWidth, cur.color, 12, 34);
              rt.particles.burstSparks(ball.x, ball.y, cur.color, 36, 180, 740, 0.82);
              rt.particles.burstConfetti(cx, cy, ["#f472b6", "#22d3ee", "#facc15", "#34d399", "#a78bfa", "#ffffff"], 180, Math.PI * 2);
              rt.particles.addShake(18);
              rt.emitEvent({
                t: tReal,
                type: "celebratory_chord",
                instrument: "kalimba_glock",
                midi: melody[noteIdx % melody.length],
                dur: 1.25,
                gain: 0.36,
                pan: 0.5,
                meta: { ringIdx: 320 },
              });
              noteIdx++;
              phase = "cleared";
              climaxTime = tReal;
              lastConfettiT = 0;
              break;
            } else {
              if (ringsCleared % 4 === 0 || ringsCleared > 300) {
                rt.particles.shatterRing(cx, cy, cur.r, cur.gapAngle - cur.gapWidth * 0.5, cur.gapWidth, cur.color, 4, 8);
              }
              if (ringsCleared % 2 === 0 || ringsCleared > 305) {
                rt.particles.burstSparks(ball.x, ball.y, cur.color, 4, 120, 380, 0.32);
              }
              if (tReal - lastShatterEmit >= 0.095) {
                lastShatterEmit = tReal;
                rt.emitEvent({
                  t: tReal,
                  type: "ring_shatter",
                  instrument: "kalimba_glock",
                  midi: melody[noteIdx % melody.length],
                  dur: 0.32,
                  gain: 0.19,
                  pan: pan,
                });
                noteIdx++;
              }
              var spEsc = Math.sqrt(ball.vx * ball.vx + ball.vy * ball.vy) || 1;
              if (spEsc < baseSpeed * 0.96) {
                ball.vx = (ball.vx / spEsc) * baseSpeed;
                ball.vy = (ball.vy / spEsc) * baseSpeed;
              }
              continue;
            }
          } else {
            // Bounce off ring wall
            ball.x = cx + nx * (hitDist - 0.6);
            ball.y = cy + ny * (hitDist - 0.6);
            var vn = ball.vx * nx + ball.vy * ny;
            if (vn > 0) {
              var rest = 1.01;
              ball.vx -= (1 + rest) * vn * nx;
              ball.vy -= (1 + rest) * vn * ny;
              var tx = -ny;
              var ty = nx;
              var toGap = Core.angleDiff(cur.gapAngle, hitAng);
              var guide = isLast
                ? (canEscapeFinal && reversingGapBounces >= 4 ? (toGap > 0 ? 180 : -180) : (rt.physRng() - 0.5) * 110)
                : (toGap > 0 ? 1 : -1) * Number(p.gapGuide || 210);
              ball.vx += tx * guide;
              ball.vy += ty * guide;
              var sp = Math.sqrt(ball.vx * ball.vx + ball.vy * ball.vy) || 1;
              var csp = Core.clamp(sp, minSpeed, maxSpeed);
              ball.vx = (ball.vx / sp) * csp;
              ball.vy = (ball.vy / sp) * csp;
              rt.telemetry.maxSpeedObserved = Math.max(rt.telemetry.maxSpeedObserved, csp);

              cur.flash = 1.0;
              totalBounces++;
              if (isLast) {
                cur.omega = -cur.omega * (Math.abs(cur.omega) < 2.6 ? 1.06 : 1.0);
                reversingGapBounces++;
                rt.particles.addShake(5.5);
                rt.particles.burstSparks(ball.x, ball.y, cur.color, 16, 150, 520, 0.48);
              }

              ball.hue = (ball.hue + 14) % 360;
              ball.color = Core.hslToHex(ball.hue, 100, 62);
              ball.pulse = 0.65;

              if (tReal - lastNoteTime >= 0.055) {
                lastNoteTime = tReal;
                rt.emitEvent({
                  t: tReal,
                  type: "note",
                  instrument: "kalimba_glock",
                  midi: melody[noteIdx % melody.length] + (isLast ? 12 : 0),
                  dur: 0.28,
                  gain: isLast ? 0.25 : 0.17,
                  pan: Core.clamp(ball.x / W, 0.12, 0.88),
                });
                noteIdx++;
              }
            }
            break;
          }
        }

        if (ball.y - ball.r < hudBottom) {
          rt.telemetry.hudViolations++;
          ball.y = hudBottom + ball.r;
          if (ball.vy < 0) ball.vy = -ball.vy;
        }
        if (ball.x - ball.r < 0 || ball.x + ball.r > W) rt.telemetry.wallViolations++;
        if (ball.y + ball.r > H) rt.telemetry.floorViolations++;
        if (phase !== "playing") break;
      }

      ball.hue = (ball.hue + dtReal * 180) % 360;
      ball.color = Core.hslToHex(ball.hue, 100, 62);
      ball.pulse = Math.max(0, ball.pulse - dtReal * 4.5);
      ball.trailPts.push({ x: ball.x, y: ball.y, c: ball.color, r: ball.r });
      if (ball.trailPts.length > 34) ball.trailPts.shift();
      rt.particles.update(dtReal);
    }

    function drawFrame(ctx) {
      var rem = ringsRemaining();
      if (rt.headless || !ctx) {
        rt.trackText("CAN IT ESCAPE?");
        rt.trackText("RINGS LEFT: " + rem);
        rt.trackText(Core.WATERMARK_TEXT);
        if (rem === 1 && phase === "playing") rt.trackText("LAST RING: REVERSING GAP");
        if (phase === "cleared") rt.trackText("ALL 320 CLEARED");
        return;
      }

      // Deep indigo cosmos
      var bg = ctx.createRadialGradient(cx, cy - 60, 40, cx, cy, H * 0.78);
      bg.addColorStop(0.0, "#191042");
      bg.addColorStop(0.45, "#09061d");
      bg.addColorStop(1.0, "#020208");
      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, W, H);

      Core.drawStarfield(ctx, stars, tReal);

      var sh = rt.particles.getShake();
      ctx.save();
      ctx.translate(sh.x, sh.y);

      // Offscreen rainbow comet trail
      if (rt.trail) {
        rt.trail.fade(0.11);
        var tc = rt.trail.ctx;
        if (tc && phase === "playing") {
          tc.save();
          tc.globalCompositeOperation = "lighter";
          tc.shadowColor = ball.color;
          tc.shadowBlur = 18;
          tc.fillStyle = Core.hexToRgba(ball.color, 0.65);
          tc.beginPath();
          tc.arc(ball.x, ball.y, ball.r * 0.92, 0, Math.PI * 2);
          tc.fill();
          tc.restore();
        }
        rt.trail.composite(ctx, 0.92);
      }

      // Draw all remaining rings (bulk thin outer rings without shadowBlur for blazing speed)
      ctx.save();
      ctx.lineCap = "round";
      for (var i = RING_COUNT - 1; i >= innerIdx; i--) {
        var rg = rings[i];
        var isInner = i === innerIdx;
        var isLast = i === RING_COUNT - 1;
        var a0 = rg.gapAngle + rg.gapWidth * 0.5;
        var a1 = rg.gapAngle + Math.PI * 2 - rg.gapWidth * 0.5;

        ctx.beginPath();
        ctx.arc(cx, cy, rg.r, a0, a1);
        if (isInner || isLast) {
          ctx.save();
          ctx.shadowColor = rg.flash > 0.2 ? "#ffffff" : rg.color;
          ctx.shadowBlur = isLast && rem === 1 ? 30 : 18;
          ctx.strokeStyle = rg.flash > 0.3 ? "#ffffff" : rg.color;
          ctx.lineWidth = isLast && rem === 1 ? 14 : (isInner ? 6.5 : 3.5);
          ctx.stroke();
          ctx.restore();
        } else {
          ctx.strokeStyle = rg.color;
          ctx.lineWidth = 2.4;
          ctx.stroke();
        }
      }
      ctx.restore();

      // Rainbow comet tail ribbon
      if (ball.trailPts.length > 1 && phase === "playing") {
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        for (var ti = 0; ti < ball.trailPts.length; ti++) {
          var tp = ball.trailPts[ti];
          var tf = (ti + 1) / ball.trailPts.length;
          ctx.globalAlpha = tf * 0.48;
          ctx.fillStyle = tp.c;
          ctx.beginPath();
          ctx.arc(tp.x, tp.y, tp.r * (0.25 + 0.72 * tf), 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.restore();
      }

      // Hero ball
      if (phase === "playing" || holdTimer < 1.1) {
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        var br = ball.r * (1 + ball.pulse * 0.24);
        ctx.shadowColor = ball.color;
        ctx.shadowBlur = 32;
        var grad = ctx.createRadialGradient(ball.x, ball.y, 1, ball.x, ball.y, br);
        grad.addColorStop(0, "#ffffff");
        grad.addColorStop(0.5, ball.color);
        grad.addColorStop(1, Core.hexToRgba(ball.color, 0.2));
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.arc(ball.x, ball.y, br, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();

        ctx.fillStyle = "#ffffff";
        ctx.beginPath();
        ctx.arc(ball.x, ball.y, br * 0.5, 0, Math.PI * 2);
        ctx.fill();
      }

      rt.particles.draw(ctx);
      ctx.restore();

      // Top HUD
      rt.drawWatermark(ctx);
      rt.drawGlowText(ctx, "CAN IT ESCAPE?", cx, 146, {
        font: "900 68px " + Core.FONT_DISPLAY,
        fill: "#ffffff",
        glow: "#a855f7",
        blur: 24,
        maxWidth: 960,
      });

      var pillCol = Core.hslToHex((tReal * 90) % 360, 95, 62);
      rt.drawPill(ctx, cx - 260, 224, 520, 94, "rgba(12, 8, 30, 0.84)", pillCol, 47, pillCol, 22);
      rt.drawGlowText(ctx, "RINGS LEFT: " + rem, cx, 272, {
        font: "900 50px " + Core.FONT_DISPLAY,
        fill: "#ffffff",
        glow: pillCol,
        blur: 18,
      });

      // Rainbow progress bar
      var barW = 680;
      var barH = 18;
      var bx = cx - barW * 0.5;
      var by = 348;
      var prog = ringsCleared / RING_COUNT;
      rt.drawPill(ctx, bx, by, barW, barH, "rgba(255,255,255,0.12)", "rgba(255,255,255,0.28)", 9);
      if (prog > 0.005) {
        ctx.save();
        var rGrad = ctx.createLinearGradient(bx, by, bx + barW, by);
        rGrad.addColorStop(0.0, "#f43f5e");
        rGrad.addColorStop(0.25, "#facc15");
        rGrad.addColorStop(0.5, "#34d399");
        rGrad.addColorStop(0.75, "#38bdf8");
        rGrad.addColorStop(1.0, "#c084fc");
        Core.roundRectPath(ctx, bx, by, Math.max(16, barW * prog), barH, 9);
        ctx.fillStyle = rGrad;
        ctx.shadowColor = pillCol;
        ctx.shadowBlur = 14;
        ctx.fill();
        ctx.restore();
      }

      if (rem === 1 && phase === "playing") {
        var pulseA = 0.72 + 0.28 * Math.sin(tReal * 14);
        ctx.save();
        ctx.globalAlpha = pulseA;
        rt.drawPill(ctx, cx - 355, H - 255, 710, 84, "rgba(88, 28, 135, 0.86)", "#f472b6", 42, "#e879f9", 28);
        rt.drawGlowText(ctx, "LAST RING: REVERSING GAP", cx, H - 213, {
          font: "900 40px " + Core.FONT_DISPLAY,
          fill: "#fdf4ff",
          glow: "#f472b6",
          blur: 18,
          maxWidth: 660,
        });
        ctx.restore();
      }

      if (phase === "cleared") {
        var fade = Core.clamp(holdTimer / 0.35, 0, 1);
        ctx.save();
        ctx.globalAlpha = fade;
        rt.drawPill(ctx, cx - 420, cy - 145, 840, 290, "rgba(18, 10, 42, 0.90)", pillCol, 40, pillCol, 38);
        rt.drawGlowText(ctx, "ALL 320 CLEARED", cx, cy - 30, {
          font: "900 72px " + Core.FONT_DISPLAY,
          fill: "#fef08a",
          glow: "#facc15",
          blur: 30,
          maxWidth: 780,
        });
        rt.drawGlowText(ctx, "IN " + (climaxTime || tReal).toFixed(2) + " SECONDS", cx, cy + 58, {
          font: "800 38px " + Core.FONT_UI,
          fill: "#67e8f9",
          glow: "#22d3ee",
          blur: 16,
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
        var done = (phase === "cleared" && holdTimer >= HOLD_SEC) || tReal >= 40.0;
        return { t: tReal, done: done, phase: phase };
      },
      getDebugState: function () {
        var revDur = reversingGapStart == null ? 0 : ((climaxTime || tReal) - reversingGapStart);
        return {
          mode: "mega_rings_rainbow",
          seed: rt.seed,
          phase: phase,
          durationSec: Number(tReal.toFixed(3)),
          climaxTime: climaxTime == null ? null : Number(climaxTime.toFixed(3)),
          ringsCleared: ringsCleared,
          ringsRemaining: ringsRemaining(),
          reversingGapDuration: Number(revDur.toFixed(3)),
          reversingGapBounces: reversingGapBounces,
          slowMoActive: slowMoActive,
          totalBounces: totalBounces,
          melodyKey: melodyKey,
          hudViolations: rt.telemetry.hudViolations,
          wallViolations: rt.telemetry.wallViolations,
          floorViolations: rt.telemetry.floorViolations,
          maxSpeedObserved: Number(rt.telemetry.maxSpeedObserved.toFixed(2)),
          texts: rt.getTexts(),
          watermark: rt.getWatermarkState(),
          climaxValid: (
            phase === "cleared" &&
            ringsCleared === RING_COUNT &&
            revDur >= 2.0 &&
            tReal >= 22.0 &&
            tReal <= 34.0 &&
            rt.telemetry.hudViolations === 0
          ),
          summary: "ALL 320 CLEARED in " + (climaxTime || tReal).toFixed(2) + "s (reversing gap " + revDur.toFixed(2) + "s, " + reversingGapBounces + " bounces)",
          title: "320 Rainbow Rings Escape Challenge",
          caption: "Can one neon ball slice through all 320 rainbow rings and beat the reversing final gap? Sound ON for kalimba ASMR!\n#oddlysatisfying #physics #asmr #simulation #shorts",
        };
      },
    };
  }

  Core.registerTheme("mega_rings_rainbow", createMegaRingsTheme);
})(typeof globalThis !== "undefined" ? globalThis : this);
