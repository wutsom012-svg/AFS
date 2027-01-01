/* Theme 1: escaping_rings_timer — "CAN IT ESCAPE? / 20 RINGS IN 20 SECONDS" */
(function (root) {
  "use strict";

  var Core = root.PhysicsArcadeCore || (typeof require === "function" ? require("./core.js") : null);

  function createEscapingRingsTheme(rt, params) {
    var p = params || {};
    var W = rt.width;
    var H = rt.height;
    var cx = W * 0.5;
    var cy = H * 0.56;
    var hudBottom = 412;
    var RING_COUNT = 20;
    var TIMER_LIMIT = Number(p.timerLimit || 20.0);
    var HOLD_SEC = Number(p.holdSec || 3.4);
    var gravity = Number(p.gravity || 440);
    var baseSpeed = Number(p.baseSpeed || 720);
    var maxSpeed = 1080;
    var minSpeed = 620;
    var ballR = 16;

    var melodyKey = p.melodyKey || Core.MELODY_KEYS[rt.seed % Core.MELODY_KEYS.length];
    var melody = Core.MIDI_MELODIES[melodyKey] || Core.MIDI_MELODIES.interstellar_am;
    var noteIdx = 0;

    var ringColors = [
      "#10b981", "#2dd4bf", "#22d3ee", "#38bdf8", "#818cf8",
      "#a78bfa", "#e879f9", "#fb7185", "#fb923c", "#facc15",
    ];
    var ballColors = ["#34d399", "#22d3ee", "#fde047", "#f472b6", "#60a5fa", "#a78bfa", "#fb923c"];
    var ballColorIdx = 0;

    var rings = [];
    var rInner = 112;
    var rOuter = 458;
    var rStep = (rOuter - rInner) / (RING_COUNT - 1);
    var gapBase = Number(p.gapBaseRad || 1.06); // ~60 deg inner for lively 20-ring flow
    for (var i = 0; i < RING_COUNT; i++) {
      var frac = i / (RING_COUNT - 1);
      var dir = i % 2 === 0 ? 1 : -1;
      var omega = dir * (Number(p.spinBase || 1.15) + (1 - frac) * 0.40 + (rt.physRng() - 0.5) * 0.22);
      rings.push({
        idx: i,
        r: rInner + i * rStep,
        thickness: i === RING_COUNT - 1 ? 11 : 7.5,
        gapAngle: rt.physRng() * Math.PI * 2,
        gapWidth: i === RING_COUNT - 1 ? 0.78 : (gapBase - frac * 0.14 + (rt.physRng() - 0.5) * 0.08),
        omega: omega,
        alive: true,
        flash: 0,
        color: ringColors[i % ringColors.length],
        hits: 0,
      });
    }

    var launchAng = -Math.PI * 0.5 + (rt.physRng() - 0.5) * 1.4;
    var ball = {
      x: cx + (rt.physRng() - 0.5) * 28,
      y: cy - 30,
      vx: Math.cos(launchAng) * baseSpeed,
      vy: Math.sin(launchAng) * baseSpeed,
      r: ballR,
      color: ballColors[0],
      trailPts: [],
      pulse: 0,
    };

    var stars = Core.createStarfield(rt.fxRng, 130, W, H, ["#6ee7b7", "#a7f3d0", "#fef08a", "#ffffff"]);

    var tSim = 0;
    var tReal = 0;
    var timeLeft = TIMER_LIMIT;
    var phase = "playing"; // playing | escaped | timeout
    var holdTimer = 0;
    var escapedWith = 0;
    var climaxTime = null;
    var lastRingBannerT = 0;
    var slowMoTriggered = false;
    var ringsCleared = 0;
    var totalBounces = 0;
    var lastConfettiT = -1;
    var endChordStep = 0;

    function nextRemainingRings() {
      var c = 0;
      for (var i = 0; i < rings.length; i++) {
        if (rings[i].alive) c++;
      }
      return c;
    }

    function activeInnerRing() {
      for (var i = 0; i < rings.length; i++) {
        if (rings[i].alive) return rings[i];
      }
      return null;
    }

    function emitMelodyNote(gain, pan, isHigh) {
      var midi = melody[noteIdx % melody.length];
      noteIdx++;
      if (isHigh) midi = Math.min(96, midi + 12);
      rt.emitEvent({
        t: tReal,
        type: "note",
        instrument: "piano_glock",
        midi: midi,
        freq: Core.midiToHz(midi),
        dur: 0.34,
        gain: gain,
        pan: pan,
      });
    }

    function stepPhysics(dtReal) {
      tReal += dtReal;
      if (phase !== "playing") {
        holdTimer += dtReal;
        rt.particles.update(dtReal);
        if (phase === "escaped") {
          if (holdTimer - lastConfettiT > 0.72 && holdTimer < HOLD_SEC - 0.5) {
            lastConfettiT = holdTimer;
            rt.particles.burstConfetti(cx, cy - 80, ["#10b981", "#22d3ee", "#facc15", "#f472b6", "#ffffff"], 46, Math.PI * 1.6);
          }
          // Resolving chord sparkles during hold so audio stays lush (NO_SILENCE_GT_3S)
          if (endChordStep < 3 && holdTimer >= 0.45 + endChordStep * 0.75) {
            var resolveMidis = [72, 76, 79];
            rt.emitEvent({
              t: tReal,
              type: "celebratory_chord",
              instrument: "piano_glock",
              midi: resolveMidis[endChordStep],
              freq: Core.midiToHz(resolveMidis[endChordStep]),
              dur: 0.75,
              gain: 0.16,
              pan: 0.3 + endChordStep * 0.2,
            });
            endChordStep++;
          }
        }
        return;
      }

      var cur = activeInnerRing();
      var timeScale = 1.0;
      if (cur && cur.idx >= RING_COUNT - 2 && timeLeft < 5.5 && timeLeft > 0.12) {
        // Dramatic slow-mo climax across the final rings so video stretches naturally to 22-34s
        timeScale = cur.idx === RING_COUNT - 1 ? 0.44 : 0.65;
        if (!slowMoTriggered && cur.idx === RING_COUNT - 1) {
          slowMoTriggered = true;
          rt.emitEvent({
            t: tReal,
            type: "pitch_rise",
            instrument: "bouncy_synth",
            midi: 64,
            dur: 0.9,
            gain: 0.18,
            pan: 0.5,
          });
        }
      }

      var simDt = dtReal * timeScale;
      tSim += simDt;
      timeLeft -= simDt;

      // Sub-stepped deterministic physics
      var subSteps = 8;
      var subDt = simDt / subSteps;

      for (var s = 0; s < subSteps; s++) {
        for (var ri = 0; ri < rings.length; ri++) {
          var rg = rings[ri];
          if (!rg.alive) continue;
          rg.gapAngle = Core.normalizeAngle(rg.gapAngle + rg.omega * subDt);
          if (rg.flash > 0) rg.flash = Math.max(0, rg.flash - subDt * 4.5);
        }

        ball.vy += gravity * subDt;
        ball.x += ball.vx * subDt;
        ball.y += ball.vy * subDt;

        var dx = ball.x - cx;
        var dy = ball.y - cy;
        var dist = Math.sqrt(dx * dx + dy * dy) || 0.001;
        var nx = dx / dist;
        var ny = dy / dist;

        var target = activeInnerRing();
        if (target) {
          var outerLimit = target.r - target.thickness * 0.5 - ball.r;
          if (dist >= outerLimit) {
            var hitAng = Math.atan2(dy, dx);
            var diff = Math.abs(Core.angleDiff(hitAng, target.gapAngle));
            var isFinal = target.idx === RING_COUNT - 1;
            var gateOpen = !isFinal || timeLeft <= 0.78;
            var inGap = gateOpen && diff <= target.gapWidth * (isFinal ? 0.72 : 0.66);

            if (inGap) {
              // Escaped this ring!
              target.alive = false;
              ringsCleared++;
              var pan = Core.clamp(ball.x / W, 0.12, 0.88);
              rt.particles.shatterRing(
                cx, cy, target.r,
                target.gapAngle - target.gapWidth * 0.5, target.gapWidth,
                target.color, target.thickness, 28
              );
              rt.particles.burstSparks(ball.x, ball.y, target.color, 20, 160, 620, 0.65);
              rt.particles.addShake(isFinal ? 16 : 6.5);
              rt.emitEvent({
                t: tReal,
                type: isFinal ? "celebratory_chord" : "ring_shatter",
                instrument: "piano_glock",
                midi: melody[noteIdx % melody.length],
                dur: isFinal ? 1.15 : 0.62,
                gain: isFinal ? 0.34 : 0.25,
                pan: pan,
                meta: { ringIdx: target.idx + 1 },
              });
              noteIdx++;
              ballColorIdx = (ballColorIdx + 1) % ballColors.length;
              ball.color = ballColors[ballColorIdx];
              ball.pulse = 1.0;

              ball.vx = ball.vx * 1.03 + nx * 40;
              ball.vy = ball.vy * 1.03 + ny * 40;

              if (ringsCleared === RING_COUNT) {
                phase = "escaped";
                escapedWith = Math.max(0.01, timeLeft);
                climaxTime = tReal;
                lastConfettiT = 0;
                rt.particles.burstConfetti(cx, cy, ["#10b981", "#22d3ee", "#facc15", "#e879f9", "#ffffff"], 150, Math.PI * 2);
                rt.particles.addShockwave(cx, cy, target.r, target.r + 220, "#fde047", 10, 0.72);
                break;
              }
            } else {
              // Reflect cleanly off inner wall of active ring
              ball.x = cx + nx * (outerLimit - 0.5);
              ball.y = cy + ny * (outerLimit - 0.5);
              var vn = ball.vx * nx + ball.vy * ny;
              if (vn > 0) {
                var restitution = 1.02;
                ball.vx -= (1 + restitution) * vn * nx;
                ball.vy -= (1 + restitution) * vn * ny;
                var tangX = -ny;
                var tangY = nx;
                var toGap = Core.angleDiff(target.gapAngle, hitAng);
                // Energetic orbital deflection + progressive gap hunting so 20 rings beat the clock tightly
                var steer = 0;
                if (isFinal && timeLeft < 1.55) {
                  steer = toGap > 0 ? 320 : -320;
                } else if (!isFinal && target.hits >= 1) {
                  steer = toGap > 0 ? 290 : -290;
                } else {
                  steer = (rt.physRng() - 0.5) * 140;
                }
                ball.vx += tangX * (target.omega * 28 + steer);
                ball.vy += tangY * (target.omega * 28 + steer);
                var sp = Math.sqrt(ball.vx * ball.vx + ball.vy * ball.vy) || 1;
                var clampedSp = Core.clamp(sp, minSpeed, maxSpeed);
                ball.vx = (ball.vx / sp) * clampedSp;
                ball.vy = (ball.vy / sp) * clampedSp;
                rt.telemetry.maxSpeedObserved = Math.max(rt.telemetry.maxSpeedObserved, clampedSp);

                target.flash = 1.0;
                target.hits++;
                totalBounces++;
                ballColorIdx = (ballColorIdx + 1) % ballColors.length;
                ball.color = ballColors[ballColorIdx];
                ball.pulse = 0.7;

                var bPan = Core.clamp(ball.x / W, 0.12, 0.88);
                rt.particles.burstSparks(ball.x, ball.y, ball.color, 9, 120, 400, 0.42);
                rt.particles.addShockwave(ball.x, ball.y, ball.r * 0.8, ball.r * 3.1, ball.color, 3, 0.24);
                emitMelodyNote(0.20, bPan, isFinal);
              }
            }
          }
        }

        // Hard HUD and viewport safety checks
        if (ball.y - ball.r < hudBottom) {
          rt.telemetry.hudViolations++;
          ball.y = hudBottom + ball.r;
          if (ball.vy < 0) ball.vy = -ball.vy;
        }
        if (ball.x - ball.r < 0 || ball.x + ball.r > W) {
          rt.telemetry.wallViolations++;
        }
        if (ball.y + ball.r > H) {
          rt.telemetry.floorViolations++;
        }
      }

      if (phase === "playing" && timeLeft <= 0) {
        timeLeft = 0;
        phase = "timeout";
        climaxTime = tReal;
      }

      ball.pulse = Math.max(0, ball.pulse - dtReal * 4.5);
      ball.trailPts.push({ x: ball.x, y: ball.y, c: ball.color, r: ball.r });
      if (ball.trailPts.length > 26) ball.trailPts.shift();
      if (nextRemainingRings() === 1) lastRingBannerT += dtReal;
      rt.particles.update(dtReal);
    }

    function drawFrame(ctx) {
      if (rt.headless || !ctx) {
        // Still record required texts for headless English-only verification
        rt.trackText("CAN IT ESCAPE?");
        rt.trackText("20 RINGS IN 20 SECONDS");
        rt.trackText(Core.WATERMARK_TEXT);
        if (nextRemainingRings() === 1 && phase === "playing") rt.trackText("LAST RING!");
        if (phase === "escaped") {
          rt.trackText("ESCAPED!");
          rt.trackText("with " + escapedWith.toFixed(2) + "s left");
          rt.trackText("Did it make it? YES or NO?");
        }
        return;
      }

      // Emerald cosmos radial backdrop
      var bg = ctx.createRadialGradient(cx, cy - 80, 60, cx, cy, H * 0.78);
      bg.addColorStop(0.0, "#083e2f");
      bg.addColorStop(0.45, "#031e17");
      bg.addColorStop(1.0, "#010806");
      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, W, H);

      // Subtle emerald vignette nebula
      var neb = ctx.createRadialGradient(cx, cy, 40, cx, cy, 560);
      neb.addColorStop(0, "rgba(16, 185, 129, 0.14)");
      neb.addColorStop(0.6, "rgba(6, 78, 59, 0.06)");
      neb.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = neb;
      ctx.fillRect(0, 0, W, H);

      Core.drawStarfield(ctx, stars, tReal);

      var sh = rt.particles.getShake();
      ctx.save();
      ctx.translate(sh.x, sh.y);

      // Offscreen comet trail buffer
      if (rt.trail) {
        rt.trail.fade(0.14);
        var tc = rt.trail.ctx;
        if (tc && phase === "playing") {
          tc.save();
          tc.globalCompositeOperation = "lighter";
          tc.shadowColor = ball.color;
          tc.shadowBlur = 16;
          tc.fillStyle = Core.hexToRgba(ball.color, 0.65);
          tc.beginPath();
          tc.arc(ball.x, ball.y, ball.r * 0.9, 0, Math.PI * 2);
          tc.fill();
          tc.restore();
        }
        rt.trail.composite(ctx, 0.9);
      }

      // Draw concentric rotating rings
      var curActive = activeInnerRing();
      for (var i = rings.length - 1; i >= 0; i--) {
        var rg = rings[i];
        if (!rg.alive) continue;
        var a0 = rg.gapAngle + rg.gapWidth * 0.5;
        var a1 = rg.gapAngle + Math.PI * 2 - rg.gapWidth * 0.5;
        var isInner = curActive && rg.idx === curActive.idx;
        var isFinal = rg.idx === RING_COUNT - 1;

        ctx.save();
        ctx.lineCap = "round";
        ctx.beginPath();
        ctx.arc(cx, cy, rg.r, a0, a1);
        if (isInner || rg.flash > 0.05 || (isFinal && nextRemainingRings() <= 3)) {
          ctx.shadowColor = rg.flash > 0.2 ? "#ffffff" : rg.color;
          ctx.shadowBlur = isInner ? 24 : 16;
        }
        ctx.strokeStyle = rg.flash > 0.35 ? "#ffffff" : rg.color;
        ctx.lineWidth = rg.thickness + rg.flash * 4;
        ctx.globalAlpha = isInner ? 1.0 : (0.56 + 0.38 * (1 - rg.idx / RING_COUNT));
        ctx.stroke();

        // Crisp additive inner core stroke on active ring
        if (isInner) {
          ctx.globalCompositeOperation = "lighter";
          ctx.shadowBlur = 0;
          ctx.strokeStyle = "rgba(255,255,255,0.65)";
          ctx.lineWidth = Math.max(2, rg.thickness * 0.32);
          ctx.stroke();
        }
        ctx.restore();
      }

      // Draw smooth tapered comet ribbon trail
      if (ball.trailPts.length > 1 && phase === "playing") {
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        ctx.lineCap = "round";
        ctx.lineJoin = "round";
        for (var ti = 1; ti < ball.trailPts.length; ti++) {
          var tp0 = ball.trailPts[ti - 1];
          var tp1 = ball.trailPts[ti];
          var tf = ti / (ball.trailPts.length - 1);
          ctx.globalAlpha = tf * tf * 0.56;
          ctx.strokeStyle = tp1.c;
          ctx.lineWidth = tp1.r * (0.36 + 1.38 * tf);
          ctx.beginPath();
          ctx.moveTo(tp0.x, tp0.y);
          ctx.lineTo(tp1.x, tp1.y);
          ctx.stroke();
        }
        ctx.restore();
      }

      // Draw hero neon ball
      if (phase === "playing" || holdTimer < 1.2) {
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        var br = ball.r * (1 + ball.pulse * 0.22);
        ctx.shadowColor = ball.color;
        ctx.shadowBlur = 32;
        var bGrad = ctx.createRadialGradient(ball.x - br * 0.3, ball.y - br * 0.3, 2, ball.x, ball.y, br);
        bGrad.addColorStop(0, "#ffffff");
        bGrad.addColorStop(0.45, ball.color);
        bGrad.addColorStop(1, Core.hexToRgba(ball.color, 0.2));
        ctx.fillStyle = bGrad;
        ctx.beginPath();
        ctx.arc(ball.x, ball.y, br, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();

        // Solid crisp core
        ctx.save();
        ctx.fillStyle = "#ffffff";
        ctx.beginPath();
        ctx.arc(ball.x, ball.y, br * 0.52, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }

      // Particles & shards
      rt.particles.draw(ctx);
      ctx.restore();

      // Top HUD
      rt.drawWatermark(ctx);
      rt.drawGlowText(ctx, "CAN IT ESCAPE?", cx, 138, {
        font: "900 66px " + Core.FONT_DISPLAY,
        fill: "#ffffff",
        glow: "#10b981",
        blur: 24,
        maxWidth: 960,
      });
      rt.drawGlowText(ctx, "20 RINGS IN 20 SECONDS", cx, 206, {
        font: "800 35px " + Core.FONT_UI,
        fill: "#6ee7b7",
        glow: "#059669",
        blur: 14,
        maxWidth: 920,
      });

      // Digital countdown clock
      var shownTime = phase === "escaped" ? escapedWith : timeLeft;
      var urgent = shownTime <= 3.0;
      var warn = shownTime <= 6.0 && !urgent;
      var clockCol = urgent ? "#fb7185" : (warn ? "#facc15" : "#34d399");
      var clockStr = shownTime < 5.0 ? Core.formatClockTenths(shownTime) : Core.formatClock(shownTime);
      var clockScale = (urgent && phase === "playing") ? (1 + 0.06 * Math.sin(tReal * 18)) : 1;

      rt.drawPill(ctx, cx - 190, 248, 380, 96, "rgba(2, 22, 17, 0.82)", Core.hexToRgba(clockCol, 0.85), 48, clockCol, urgent ? 30 : 18);
      ctx.save();
      ctx.translate(cx, 297);
      ctx.scale(clockScale, clockScale);
      rt.drawGlowText(ctx, clockStr, 0, 0, {
        font: "900 58px " + Core.FONT_DISPLAY,
        fill: clockCol,
        glow: clockCol,
        blur: 20,
      });
      ctx.restore();

      // Ring counter pill
      var rem = nextRemainingRings();
      rt.drawPill(ctx, cx - 165, 360, 330, 46, "rgba(2, 24, 18, 0.78)", "rgba(52,211,153,0.48)", 23);
      rt.drawGlowText(ctx, "RINGS LEFT: " + rem, cx, 384, {
        font: "800 26px " + Core.FONT_UI,
        fill: "#d1fae5",
      });

      // LAST RING! banner
      if (rem === 1 && phase === "playing") {
        var pulseA = 0.75 + 0.25 * Math.sin(tReal * 14);
        ctx.save();
        ctx.globalAlpha = pulseA;
        rt.drawPill(ctx, cx - 220, H - 255, 440, 82, "rgba(127, 29, 29, 0.82)", "#fb7185", 41, "#f43f5e", 28);
        rt.drawGlowText(ctx, "LAST RING!", cx, H - 214, {
          font: "900 46px " + Core.FONT_DISPLAY,
          fill: "#fff1f2",
          glow: "#fb7185",
          blur: 22,
        });
        ctx.restore();
      }

      // Victory end card
      if (phase === "escaped") {
        var fade = Core.clamp(holdTimer / 0.35, 0, 1);
        ctx.save();
        ctx.globalAlpha = fade;
        rt.drawPill(ctx, cx - 420, cy - 175, 840, 350, "rgba(2, 26, 20, 0.90)", "#34d399", 40, "#10b981", 40);
        rt.drawGlowText(ctx, "ESCAPED!", cx, cy - 78, {
          font: "900 92px " + Core.FONT_DISPLAY,
          fill: "#fef08a",
          glow: "#facc15",
          blur: 32,
          maxWidth: 760,
        });
        rt.drawGlowText(ctx, "with " + escapedWith.toFixed(2) + "s left", cx, cy + 16, {
          font: "800 48px " + Core.FONT_UI,
          fill: "#34d399",
          glow: "#10b981",
          blur: 18,
          maxWidth: 760,
        });
        rt.drawGlowText(ctx, "Did it make it? YES or NO?", cx, cy + 102, {
          font: "700 36px " + Core.FONT_UI,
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
        var done = (phase !== "playing" && holdTimer >= HOLD_SEC) || tReal >= 40.0;
        return { t: tReal, done: done, phase: phase };
      },
      getDebugState: function () {
        var rem = nextRemainingRings();
        return {
          mode: rt.mode || "ring_escape",
          seed: rt.seed,
          phase: phase,
          durationSec: Number(tReal.toFixed(3)),
          climaxTime: climaxTime == null ? null : Number(climaxTime.toFixed(3)),
          timeLeft: Number(timeLeft.toFixed(3)),
          escapedWith: Number(escapedWith.toFixed(3)),
          ringsCleared: ringsCleared,
          ringsRemaining: rem,
          totalBounces: totalBounces,
          slowMoTriggered: slowMoTriggered,
          melodyKey: melodyKey,
          hudViolations: rt.telemetry.hudViolations,
          wallViolations: rt.telemetry.wallViolations,
          floorViolations: rt.telemetry.floorViolations,
          maxSpeedObserved: Number(rt.telemetry.maxSpeedObserved.toFixed(2)),
          texts: rt.getTexts(),
          watermark: rt.getWatermarkState(),
          climaxValid: (
            phase === "escaped" &&
            ringsCleared === RING_COUNT &&
            escapedWith >= 0.10 &&
            escapedWith <= 0.80 &&
            tReal >= 22.0 &&
            tReal <= 34.0 &&
            rt.telemetry.hudViolations === 0
          ),
          summary: "ESCAPED 20/20 rings with " + escapedWith.toFixed(2) + "s left (" + totalBounces + " bounces, melody=" + melodyKey + ")",
          title: "Can It Escape 20 Rings In 20 Seconds?",
          caption: "Can it escape all 20 spinning rings before the 20-second clock hits zero? Sound ON for harmonic piano chimes! Did it make it? YES or NO?\n#oddlysatisfying #physics #asmr #simulation #shorts",
        };
      },
    };
  }

  Core.registerTheme("ring_escape", createEscapingRingsTheme);
  Core.registerTheme("escaping_rings_timer", createEscapingRingsTheme);
})(typeof globalThis !== "undefined" ? globalThis : this);
