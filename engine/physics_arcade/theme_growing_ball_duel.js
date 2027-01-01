/* Theme: growing_ball_duel — "WHO FILLS THE RING FIRST? / CYAN vs MAGENTA GROW ON EVERY BOUNCE" */
(function (root) {
  "use strict";

  var Core = root.PhysicsArcadeCore || (typeof require === "function" ? require("./core.js") : null);

  function createGrowingBallDuelTheme(rt, params) {
    var p = params || {};
    var W = rt.width;
    var H = rt.height;
    var cx = W * 0.5;
    var cy = H * 0.57;
    var hudBottom = 412;
    var arenaR = 452;
    var HOLD_SEC = Number(p.holdSec || 3.2);
    var WIN_R = Number(p.winRadius || 236);
    var START_R = Number(p.startRadius || 26);
    var GRAVITY = Number(p.gravity || 560);
    var growPerWall = Number(p.growPerWall || 2.15);
    var growPerClash = Number(p.growPerClash || 4.8);
    var minSpeed = 540;
    var maxSpeed = 1040;

    var melodyKey = p.melodyKey || Core.MELODY_KEYS[(rt.seed + 1) % Core.MELODY_KEYS.length];
    var melody = Core.MIDI_MELODIES[melodyKey] || Core.MIDI_MELODIES.canon_d;
    var noteIdx = 0;

    function makeOrb(id, name, color, accent, xOff, angOffset) {
      var ang = -Math.PI * 0.35 + angOffset + (rt.physRng() - 0.5) * 0.65;
      var sp = 680 + rt.physRng() * 140;
      return {
        id: id,
        name: name,
        color: color,
        accent: accent,
        x: cx + xOff,
        y: cy - 60 + (rt.physRng() - 0.5) * 80,
        vx: Math.cos(ang) * sp,
        vy: Math.sin(ang) * sp,
        r: START_R,
        bounces: 0,
        clashes: 0,
        pulse: 0,
        trailPts: [],
      };
    }

    var orbA = makeOrb("cyan", "CYAN", "#22d3ee", "#67e8f9", -135, 0.25);
    var orbB = makeOrb("magenta", "MAGENTA", "#f472b6", "#fbcfe8", 135, Math.PI - 0.25);
    var orbs = [orbA, orbB];

    var stars = Core.createStarfield(rt.fxRng, 125, W, H, ["#67e8f9", "#fbcfe8", "#fde047", "#ffffff"]);

    var tReal = 0;
    var phase = "dueling"; // dueling | finished
    var holdTimer = 0;
    var climaxTime = null;
    var winner = null;
    var loser = null;
    var slowMoTriggered = false;
    var totalClashes = 0;
    var totalBounces = 0;
    var arenaFlash = 0;
    var lastConfettiT = -1;
    var endChordStep = 0;
    var lastLead = null;
    var leadChanges = 0;
    var lastWallAudioT = -1;
    var lastClashAudioT = -1;

    function orbPct(o) {
      return Core.clamp(((o.r - START_R) / Math.max(1, WIN_R - START_R)) * 100, 0, 100);
    }

    function emitNote(inst, pan, gain, octaveShift) {
      var midi = melody[noteIdx % melody.length];
      noteIdx++;
      if (octaveShift) midi = Core.clamp(midi + octaveShift, 48, 96);
      rt.emitEvent({
        t: tReal,
        type: "note",
        instrument: inst,
        midi: midi,
        freq: Core.midiToHz(midi),
        dur: 0.30,
        gain: gain,
        pan: pan,
      });
    }

    function finishDuel(winOrb, loseOrb) {
      if (phase !== "dueling") return;
      phase = "finished";
      winner = winOrb;
      loser = loseOrb;
      climaxTime = tReal;
      lastConfettiT = 0;
      rt.particles.addShake(18);
      rt.particles.burstSparks(loseOrb.x, loseOrb.y, loseOrb.color, 44, 180, 760, 0.78);
      rt.particles.burstConfetti(winOrb.x, winOrb.y, [winOrb.color, winOrb.accent, "#fde047", "#ffffff"], 150, Math.PI * 2);
      rt.particles.addShockwave(winOrb.x, winOrb.y, winOrb.r * 0.85, arenaR + 120, winOrb.accent, 11, 0.75);
      rt.emitEvent({
        t: tReal,
        type: "celebratory_chord",
        instrument: "piano_glock",
        midi: 76,
        dur: 1.25,
        gain: 0.34,
        pan: 0.5,
      });
    }

    function stepPhysics(dtReal) {
      tReal += dtReal;
      if (arenaFlash > 0) arenaFlash = Math.max(0, arenaFlash - dtReal * 3.8);

      if (phase !== "dueling") {
        holdTimer += dtReal;
        rt.particles.update(dtReal);
        if (holdTimer - lastConfettiT > 0.72 && holdTimer < HOLD_SEC - 0.5 && winner) {
          lastConfettiT = holdTimer;
          rt.particles.burstConfetti(cx, cy - 90, [winner.color, winner.accent, "#fde047", "#ffffff"], 44, Math.PI * 1.6);
        }
        if (endChordStep < 3 && holdTimer >= 0.45 + endChordStep * 0.75) {
          var resolveMidis = [72, 76, 84];
          rt.emitEvent({
            t: tReal,
            type: "celebratory_chord",
            instrument: "piano_glock",
            midi: resolveMidis[endChordStep],
            freq: Core.midiToHz(resolveMidis[endChordStep]),
            dur: 0.78,
            gain: 0.16,
            pan: 0.3 + endChordStep * 0.2,
          });
          endChordStep++;
        }
        return;
      }

      var maxPct = Math.max(orbPct(orbA), orbPct(orbB));
      var timeScale = 1.0;
      if (maxPct >= 88.0) {
        timeScale = 0.55;
        if (!slowMoTriggered) {
          slowMoTriggered = true;
          rt.emitEvent({
            t: tReal,
            type: "pitch_rise",
            instrument: "bouncy_synth",
            midi: 67,
            dur: 0.95,
            gain: 0.20,
            pan: 0.5,
          });
        }
      }

      var simDt = dtReal * timeScale;
      var subSteps = 6;
      var subDt = simDt / subSteps;

      for (var s = 0; s < subSteps; s++) {
        // Move both orbs under gravity inside circular arena
        for (var oi = 0; oi < orbs.length; oi++) {
          var o = orbs[oi];
          o.vy += GRAVITY * subDt;
          o.x += o.vx * subDt;
          o.y += o.vy * subDt;

          // Circular arena wall collision
          var dx = o.x - cx;
          var dy = o.y - cy;
          var dist = Math.sqrt(dx * dx + dy * dy) || 0.001;
          var limit = arenaR - 10 - o.r;
          if (dist >= limit) {
            var nx = dx / dist;
            var ny = dy / dist;
            o.x = cx + nx * (limit - 0.5);
            o.y = cy + ny * (limit - 0.5);

            var vn = o.vx * nx + o.vy * ny;
            if (vn > 0) {
              o.vx -= 2.02 * vn * nx;
              o.vy -= 2.02 * vn * ny;
              // Energetic tangential nudge so orbs keep zipping & crossing paths
              var tx = -ny;
              var ty = nx;
              var swirl = (rt.physRng() - 0.5) * 210 + (oi === 0 ? 55 : -55);
              o.vx += tx * swirl;
              o.vy += ty * swirl;

              var sp = Math.sqrt(o.vx * o.vx + o.vy * o.vy) || 1;
              var clamped = Core.clamp(sp, minSpeed, maxSpeed);
              o.vx = (o.vx / sp) * clamped;
              o.vy = (o.vy / sp) * clamped;
              rt.telemetry.maxSpeedObserved = Math.max(rt.telemetry.maxSpeedObserved, clamped);

              // Grow on every wall bounce (slightly rubber-banded before 85% so duel stays neck-and-neck!)
              var other = orbs[1 - oi];
              var behindBonus = (o.r < other.r && tReal < 20.5) ? 1.18 : 1.0;
              var jitter = 0.82 + rt.physRng() * 0.36;
              o.r = Math.min(WIN_R + 4, o.r + growPerWall * behindBonus * jitter);
              o.bounces++;
              o.pulse = 0.85;
              totalBounces++;
              arenaFlash = Math.min(1.0, arenaFlash + 0.35);

              if (!rt.headless) {
                rt.particles.burstSparks(cx + nx * (arenaR - 10), cy + ny * (arenaR - 10), o.color, 10, 120, 440, 0.42);
              }
              if (tReal - lastWallAudioT >= 0.045) {
                lastWallAudioT = tReal;
                var pan = Core.clamp(o.x / W, 0.14, 0.86);
                emitNote(oi === 0 ? "piano_glock" : "kalimba_glock", pan, 0.19, oi === 0 ? 0 : 7);
              }
            }
          }
        }

        // Elastic orb-to-orb clash collision!
        var cdx = orbB.x - orbA.x;
        var cdy = orbB.y - orbA.y;
        var cdist = Math.sqrt(cdx * cdx + cdy * cdy) || 0.001;
        var minDist = orbA.r + orbB.r;
        if (cdist < minDist) {
          var cnx = cdx / cdist;
          var cny = cdy / cdist;
          var overlap = (minDist - cdist) * 0.52;
          orbA.x -= cnx * overlap;
          orbA.y -= cny * overlap;
          orbB.x += cnx * overlap;
          orbB.y += cny * overlap;

          // Keep separated orbs strictly inside arena bounds
          for (var k = 0; k < orbs.length; k++) {
            var ob = orbs[k];
            var adx = ob.x - cx;
            var ady = ob.y - cy;
            var ad = Math.sqrt(adx * adx + ady * ady) || 0.001;
            var lim = arenaR - 10 - ob.r;
            if (ad > lim) {
              ob.x = cx + (adx / ad) * lim;
              ob.y = cy + (ady / ad) * lim;
            }
          }

          var rvx = orbB.vx - orbA.vx;
          var rvy = orbB.vy - orbA.vy;
          var velAlongNormal = rvx * cnx + rvy * cny;
          if (velAlongNormal < 0) {
            var imp = -1.04 * velAlongNormal;
            orbA.vx -= imp * cnx;
            orbA.vy -= imp * cny;
            orbB.vx += imp * cnx;
            orbB.vy += imp * cny;

            for (var kk = 0; kk < orbs.length; kk++) {
              var ok = orbs[kk];
              var osp = Math.sqrt(ok.vx * ok.vx + ok.vy * ok.vy) || 1;
              var ocl = Core.clamp(osp, minSpeed, maxSpeed);
              ok.vx = (ok.vx / osp) * ocl;
              ok.vy = (ok.vy / osp) * ocl;
            }

            // Faster orb on impact steals extra size burst!
            var spA = Math.hypot(orbA.vx, orbA.vy);
            var spB = Math.hypot(orbB.vx, orbB.vy);
            var hitter = spA >= spB ? orbA : orbB;
            var hitTarget = hitter === orbA ? orbB : orbA;
            hitter.r = Math.min(WIN_R + 4, hitter.r + growPerClash * (0.9 + rt.physRng() * 0.25));
            hitTarget.r = Math.max(START_R, hitTarget.r - growPerClash * 0.22);
            hitter.clashes++;
            hitTarget.clashes++;
            hitter.pulse = 1.0;
            hitTarget.pulse = 0.7;
            totalClashes++;

            var midX = (orbA.x + orbB.x) * 0.5;
            var midY = (orbA.y + orbB.y) * 0.5;
            rt.particles.addShake(7.5);
            if (!rt.headless) {
              rt.particles.burstSparks(midX, midY, "#fde047", 18, 160, 560, 0.48);
              rt.particles.addShockwave(midX, midY, 18, 92, hitter.accent, 4.5, 0.30);
            }
            if (tReal - lastClashAudioT >= 0.08) {
              lastClashAudioT = tReal;
              rt.emitEvent({
                t: tReal,
                type: "ring_shatter",
                instrument: "bouncy_synth",
                midi: melody[noteIdx % melody.length],
                dur: 0.36,
                gain: 0.26,
                pan: Core.clamp(midX / W, 0.18, 0.82),
              });
              noteIdx++;
            }
          }
        }

        // Track lead changes for dramatic suspense
        var curLead = orbA.r >= orbB.r ? "CYAN" : "MAGENTA";
        if (lastLead && curLead !== lastLead) {
          leadChanges++;
        }
        lastLead = curLead;

        // Hard HUD / viewport safety checks
        for (var vi = 0; vi < orbs.length; vi++) {
          var ov = orbs[vi];
          if (ov.y - ov.r < hudBottom) {
            rt.telemetry.hudViolations++;
            ov.y = hudBottom + ov.r;
            if (ov.vy < 0) ov.vy = Math.abs(ov.vy);
          }
          if (ov.x - ov.r < 0 || ov.x + ov.r > W) {
            rt.telemetry.wallViolations++;
          }
          if (ov.y + ov.r > H) {
            rt.telemetry.floorViolations++;
          }
        }

        // Check knockout condition (earliest allowed climax >= 20.5s so total video lands cleanly in 23-32s)
        if (tReal >= 20.2) {
          if (orbA.r >= WIN_R || orbB.r >= WIN_R) {
            var wOrb = orbA.r >= orbB.r ? orbA : orbB;
            var lOrb = wOrb === orbA ? orbB : orbA;
            finishDuel(wOrb, lOrb);
            break;
          }
        } else {
          // Keep pre-climax suspense capped at 94% until the 20s mark
          var capPre = START_R + (WIN_R - START_R) * 0.94;
          if (orbA.r > capPre) orbA.r = capPre;
          if (orbB.r > capPre) orbB.r = capPre;
        }
      }

      // Update pulses & motion ribbons
      for (var ti = 0; ti < orbs.length; ti++) {
        var ot = orbs[ti];
        ot.pulse = Math.max(0, ot.pulse - dtReal * 4.2);
        ot.trailPts.push({ x: ot.x, y: ot.y, r: ot.r * 0.45, c: ot.color });
        if (ot.trailPts.length > 22) ot.trailPts.shift();
      }
      rt.particles.update(dtReal);
    }

    function drawOrb(ctx, o) {
      if (o.trailPts.length > 1 && phase === "dueling") {
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        ctx.lineCap = "round";
        for (var i = 1; i < o.trailPts.length; i++) {
          var p0 = o.trailPts[i - 1];
          var p1 = o.trailPts[i];
          var f = i / (o.trailPts.length - 1);
          ctx.globalAlpha = f * f * 0.40;
          ctx.strokeStyle = o.color;
          ctx.lineWidth = Math.max(6, p1.r * f * 0.85);
          ctx.beginPath();
          ctx.moveTo(p0.x, p0.y);
          ctx.lineTo(p1.x, p1.y);
          ctx.stroke();
        }
        ctx.restore();
      }

      var br = o.r * (1 + o.pulse * 0.08);
      ctx.save();
      ctx.shadowColor = o.color;
      ctx.shadowBlur = 32;
      var grad = ctx.createRadialGradient(o.x - br * 0.28, o.y - br * 0.28, br * 0.08, o.x, o.y, br);
      grad.addColorStop(0.0, "#ffffff");
      grad.addColorStop(0.32, o.accent);
      grad.addColorStop(0.76, o.color);
      grad.addColorStop(1.0, Core.hexToRgba(o.color, 0.85));
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.arc(o.x, o.y, br, 0, Math.PI * 2);
      ctx.fill();

      ctx.shadowBlur = 0;
      ctx.lineWidth = 4;
      ctx.strokeStyle = "rgba(255,255,255,0.72)";
      ctx.stroke();

      // Clear instant-comprehension percentage inside orb
      var pctTxt = Math.round(orbPct(o)) + "%";
      var fSize = Math.round(Core.clamp(br * 0.48, 18, 66));
      ctx.fillStyle = "#040814";
      ctx.font = "900 " + fSize + "px " + Core.FONT_DISPLAY;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(pctTxt, o.x, o.y + 1);
      ctx.restore();
    }

    function drawFrame(ctx) {
      if (rt.headless || !ctx) {
        rt.trackText("GROWING BALL DUEL");
        rt.trackText("FIRST TO 100% WINS!");
        rt.trackText("CYAN");
        rt.trackText("MAGENTA");
        rt.trackText(Core.WATERMARK_TEXT);
        if (phase === "finished" && winner) {
          rt.trackText(winner.name + " WINS!");
          rt.trackText("Comment CYAN or MAGENTA!");
        }
        return;
      }

      // Deep midnight indigo cosmos backdrop
      var bg = ctx.createRadialGradient(cx, cy - 60, 80, cx, cy, H * 0.78);
      bg.addColorStop(0.0, "#17113b");
      bg.addColorStop(0.48, "#0b0a22");
      bg.addColorStop(1.0, "#04040e");
      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, W, H);

      Core.drawStarfield(ctx, stars, tReal);

      var sh = rt.particles.getShake();
      ctx.save();
      ctx.translate(sh.x, sh.y);

      // Glowing circular duel ring
      ctx.save();
      var ringGrad = ctx.createLinearGradient(cx - arenaR, cy, cx + arenaR, cy);
      ringGrad.addColorStop(0, "#22d3ee");
      ringGrad.addColorStop(0.5, "#a78bfa");
      ringGrad.addColorStop(1, "#f472b6");
      ctx.shadowColor = arenaFlash > 0.25 ? "#ffffff" : "#818cf8";
      ctx.shadowBlur = 24 + arenaFlash * 18;
      ctx.strokeStyle = arenaFlash > 0.55 ? "#ffffff" : ringGrad;
      ctx.lineWidth = 12;
      ctx.beginPath();
      ctx.arc(cx, cy, arenaR, 0, Math.PI * 2);
      ctx.stroke();

      // Subtle inner arena fill
      ctx.shadowBlur = 0;
      ctx.fillStyle = "rgba(8, 12, 30, 0.58)";
      ctx.fill();
      ctx.restore();

      // Draw both orbs (loser shatters on climax)
      if (phase === "dueling") {
        drawOrb(ctx, orbA);
        drawOrb(ctx, orbB);
      } else if (winner) {
        drawOrb(ctx, winner);
      }

      rt.particles.draw(ctx);
      ctx.restore();

      // Watermark drawn BEFORE Top HUD
      rt.drawWatermark(ctx);

      // Top HUD
      rt.drawGlowText(ctx, "GROWING BALL DUEL", cx, 124, {
        font: "900 62px " + Core.FONT_DISPLAY,
        fill: "#ffffff",
        glow: "#818cf8",
        blur: 24,
        maxWidth: 960,
      });
      rt.drawGlowText(ctx, "FIRST TO 100% WINS!", cx, 190, {
        font: "800 34px " + Core.FONT_UI,
        fill: "#fde047",
        glow: "#f59e0b",
        blur: 14,
        maxWidth: 900,
      });

      // Dual size comparison meters
      var pA = Math.round(orbPct(orbA));
      var pB = Math.round(orbPct(orbB));
      rt.drawPill(ctx, 74, 240, 444, 128, "rgba(6, 26, 40, 0.84)", "#22d3ee", 28, "#22d3ee", pA >= pB ? 24 : 10);
      rt.drawGlowText(ctx, "CYAN", 296, 276, {
        font: "900 30px " + Core.FONT_UI,
        fill: "#67e8f9",
      });
      rt.drawGlowText(ctx, pA + "%", 296, 330, {
        font: "900 48px " + Core.FONT_DISPLAY,
        fill: "#ffffff",
        glow: "#22d3ee",
        blur: 16,
      });

      rt.drawPill(ctx, 562, 240, 444, 128, "rgba(40, 10, 30, 0.84)", "#f472b6", 28, "#f472b6", pB > pA ? 24 : 10);
      rt.drawGlowText(ctx, "MAGENTA", 784, 276, {
        font: "900 30px " + Core.FONT_UI,
        fill: "#fbcfe8",
      });
      rt.drawGlowText(ctx, pB + "%", 784, 330, {
        font: "900 48px " + Core.FONT_DISPLAY,
        fill: "#ffffff",
        glow: "#f472b6",
        blur: 16,
      });

      // Climax banner
      if (phase === "finished" && winner) {
        var fade = Core.clamp(holdTimer / 0.35, 0, 1);
        ctx.save();
        ctx.globalAlpha = fade;
        rt.drawPill(ctx, cx - 420, cy - 170, 840, 340, "rgba(8, 12, 32, 0.92)", winner.color, 40, winner.color, 38);
        rt.drawGlowText(ctx, winner.name + " WINS!", cx, cy - 66, {
          font: "900 84px " + Core.FONT_DISPLAY,
          fill: winner.accent,
          glow: winner.color,
          blur: 32,
          maxWidth: 780,
        });
        rt.drawGlowText(ctx, totalClashes + " CLASHES  |  " + totalBounces + " BOUNCES", cx, cy + 28, {
          font: "800 36px " + Core.FONT_UI,
          fill: "#fde047",
          maxWidth: 760,
        });
        rt.drawGlowText(ctx, "Comment CYAN or MAGENTA!", cx, cy + 106, {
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
        var done = (phase !== "dueling" && holdTimer >= HOLD_SEC) || tReal >= 40.0;
        return { t: tReal, done: done, phase: phase };
      },
      getDebugState: function () {
        var wName = winner ? winner.name : null;
        return {
          mode: "growing_ball_duel",
          seed: rt.seed,
          phase: phase,
          durationSec: Number(tReal.toFixed(3)),
          climaxTime: climaxTime == null ? null : Number(climaxTime.toFixed(3)),
          winner: wName,
          cyanPct: Math.round(orbPct(orbA)),
          magentaPct: Math.round(orbPct(orbB)),
          totalBounces: totalBounces,
          totalClashes: totalClashes,
          leadChanges: leadChanges,
          slowMoTriggered: slowMoTriggered,
          melodyKey: melodyKey,
          hudViolations: rt.telemetry.hudViolations,
          wallViolations: rt.telemetry.wallViolations,
          floorViolations: rt.telemetry.floorViolations,
          maxSpeedObserved: Number(rt.telemetry.maxSpeedObserved.toFixed(2)),
          texts: rt.getTexts(),
          watermark: rt.getWatermarkState(),
          climaxValid: (
            phase === "finished" &&
            Boolean(winner) &&
            totalClashes >= 4 &&
            tReal >= 22.0 &&
            tReal <= 34.0 &&
            rt.telemetry.hudViolations === 0 &&
            rt.telemetry.wallViolations === 0 &&
            rt.telemetry.floorViolations === 0
          ),
          summary: (wName || "NONE") + " wins growing ball duel (" + totalClashes + " clashes, " + totalBounces + " bounces, leadChanges=" + leadChanges + ")",
          title: "Growing Ball Duel: Cyan vs Magenta — First To 100%!",
          caption: "Both neon orbs grow on every bounce and clash until one hits 100%! Sound ON for harmonic physics chimes. Comment CYAN or MAGENTA!\n#oddlysatisfying #physics #asmr #simulation #shorts",
        };
      },
    };
  }

  Core.registerTheme("growing_ball_duel", createGrowingBallDuelTheme);
})(typeof globalThis !== "undefined" ? globalThis : this);
