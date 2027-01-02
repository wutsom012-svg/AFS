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

    var orbA = makeOrb("cyan", "CYAN", "#00f5ff", "#a5f3fc", -135, 0.25);
    var orbB = makeOrb("magenta", "MAGENTA", "#ff2e97", "#fbcfe8", 135, Math.PI - 0.25);
    var orbs = [orbA, orbB];

    var stars = Core.createStarfield(rt.fxRng, 140, W, H, ["#67e8f9", "#fbcfe8", "#fde047", "#34d399", "#ffffff"]);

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

    // Cinematic polish state: dynamic 80%+ camera zoom + orb clash starburst flare
    var camZoom = 1.0;
    var maxCamZoom = 1.0;
    var camFocusX = cx;
    var camFocusY = cy;
    var clashFlare = 0;
    var clashX = cx;
    var clashY = cy;
    var clashColor = "#fde047";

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
      clashFlare = 1.0;
      clashX = winOrb.x;
      clashY = winOrb.y;
      clashColor = winOrb.accent;
      rt.particles.addShake(18);
      rt.particles.burstSparks(loseOrb.x, loseOrb.y, loseOrb.color, 44, 180, 780, 0.82);
      rt.particles.burstSparks(winOrb.x, winOrb.y, "#fef08a", 32, 160, 720, 0.72);
      rt.particles.burstConfetti(winOrb.x, winOrb.y, [winOrb.color, winOrb.accent, "#fde047", "#ffffff"], 160, Math.PI * 2);
      rt.particles.addShockwave(winOrb.x, winOrb.y, winOrb.r * 0.72, arenaR + 80, "#ffffff", 9, 0.56);
      rt.particles.addShockwave(winOrb.x, winOrb.y, winOrb.r * 0.88, arenaR + 150, winOrb.accent, 11, 0.78);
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

    function updateCamera(dtReal) {
      var pA = orbPct(orbA);
      var pB = orbPct(orbB);
      var maxPct = Math.max(pA, pB);
      var targetZoom = 1.0;
      var targetFocusX = cx;
      var targetFocusY = cy;

      if (phase === "dueling" && maxPct >= 80.0) {
        var zFrac = Core.clamp((maxPct - 80.0) / 20.0, 0, 1);
        targetZoom = 1.0 + zFrac * 0.14;
        var leadOrb = orbA.r >= orbB.r ? orbA : orbB;
        targetFocusX = Core.lerp(cx, leadOrb.x, 0.20 * zFrac);
        targetFocusY = Core.lerp(cy, leadOrb.y, 0.18 * zFrac);
      } else if (phase === "finished") {
        targetZoom = 1.03;
      }

      var rate = Math.min(1, dtReal * 3.6);
      camZoom = Core.lerp(camZoom, targetZoom, rate);
      if (camZoom > maxCamZoom) maxCamZoom = camZoom;
      camFocusX = Core.lerp(camFocusX, targetFocusX, rate);
      camFocusY = Core.lerp(camFocusY, targetFocusY, rate);
    }

    function stepPhysics(dtReal) {
      tReal += dtReal;
      if (arenaFlash > 0) arenaFlash = Math.max(0, arenaFlash - dtReal * 3.6);
      if (clashFlare > 0) clashFlare = Math.max(0, clashFlare - dtReal * 4.2);

      if (phase !== "dueling") {
        holdTimer += dtReal;
        updateCamera(dtReal);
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
              arenaFlash = Math.min(1.0, arenaFlash + 0.38);

              if (!rt.headless) {
                var wx = cx + nx * (arenaR - 10);
                var wy = cy + ny * (arenaR - 10);
                rt.particles.burstSparks(wx, wy, o.color, 12, 130, 480, 0.44);
                rt.particles.addShockwave(wx, wy, 10, 56, o.accent, 3.2, 0.24);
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
            hitTarget.pulse = 0.78;
            totalClashes++;

            var midX = (orbA.x + orbB.x) * 0.5;
            var midY = (orbA.y + orbB.y) * 0.5;
            clashFlare = 1.0;
            clashX = midX;
            clashY = midY;
            clashColor = hitter.accent;
            arenaFlash = Math.min(1.0, arenaFlash + 0.55);
            rt.particles.addShake(10.5);
            if (!rt.headless) {
              // Multi-layered high-energy clash burst (hot gold-white core + cyan + magenta + twin shockwaves)
              rt.particles.burstSparks(midX, midY, "#fef08a", 20, 180, 680, 0.56);
              rt.particles.burstSparks(midX, midY, orbA.color, 12, 140, 560, 0.50);
              rt.particles.burstSparks(midX, midY, orbB.color, 12, 140, 560, 0.50);
              rt.particles.addShockwave(midX, midY, 14, 96, "#ffffff", 5.5, 0.26);
              rt.particles.addShockwave(midX, midY, 22, 152, hitter.color, 6.0, 0.38);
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

      // Update pulses, motion ribbons, and dynamic camera
      for (var ti = 0; ti < orbs.length; ti++) {
        var ot = orbs[ti];
        ot.pulse = Math.max(0, ot.pulse - dtReal * 4.2);
        ot.trailPts.push({ x: ot.x, y: ot.y, r: ot.r * 0.45, c: ot.color });
        if (ot.trailPts.length > 26) ot.trailPts.shift();
      }
      updateCamera(dtReal);
      rt.particles.update(dtReal);
    }

    function drawOrb(ctx, o) {
      if (o.trailPts.length > 1 && phase === "dueling") {
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        ctx.lineCap = "round";
        ctx.lineJoin = "round";
        for (var i = 1; i < o.trailPts.length; i++) {
          var p0 = o.trailPts[i - 1];
          var p1 = o.trailPts[i];
          var f = i / (o.trailPts.length - 1);
          ctx.globalAlpha = f * f * 0.52;
          ctx.strokeStyle = f > 0.72 ? o.accent : o.color;
          ctx.lineWidth = Math.max(6, p1.r * (0.35 + 0.95 * f));
          ctx.beginPath();
          ctx.moveTo(p0.x, p0.y);
          ctx.lineTo(p1.x, p1.y);
          ctx.stroke();
        }
        ctx.restore();
      }

      var br = o.r * (1 + o.pulse * 0.09);

      // Additive outer neon aura halo matching ring_escape luminance
      ctx.save();
      ctx.globalCompositeOperation = "lighter";
      var aura = ctx.createRadialGradient(o.x, o.y, br * 0.5, o.x, o.y, br * 1.48);
      aura.addColorStop(0.0, Core.hexToRgba(o.color, 0.34 + o.pulse * 0.20));
      aura.addColorStop(0.55, Core.hexToRgba(o.color, 0.14));
      aura.addColorStop(1.0, "rgba(0,0,0,0)");
      ctx.fillStyle = aura;
      ctx.beginPath();
      ctx.arc(o.x, o.y, br * 1.48, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();

      ctx.save();
      ctx.shadowColor = o.color;
      ctx.shadowBlur = 36 + o.pulse * 14;
      var grad = ctx.createRadialGradient(o.x - br * 0.28, o.y - br * 0.28, br * 0.08, o.x, o.y, br);
      grad.addColorStop(0.0, "#ffffff");
      grad.addColorStop(0.28, o.accent);
      grad.addColorStop(0.72, o.color);
      grad.addColorStop(1.0, Core.hexToRgba(o.color, 0.90));
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.arc(o.x, o.y, br, 0, Math.PI * 2);
      ctx.fill();

      ctx.shadowBlur = 0;
      ctx.lineWidth = 4.5;
      ctx.strokeStyle = o.pulse > 0.4 ? "#ffffff" : "rgba(255,255,255,0.84)";
      ctx.stroke();

      // Clear instant-comprehension percentage inside orb
      var pctTxt = Math.round(orbPct(o)) + "%";
      var fSize = Math.round(Core.clamp(br * 0.48, 18, 66));
      ctx.font = "900 " + fSize + "px " + Core.FONT_DISPLAY;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.lineWidth = Math.max(3, fSize * 0.11);
      ctx.strokeStyle = "rgba(2, 4, 14, 0.85)";
      ctx.strokeText(pctTxt, o.x, o.y + 1);
      ctx.fillStyle = "#ffffff";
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
        if (phase === "dueling" && Math.max(orbPct(orbA), orbPct(orbB)) >= 85.0) {
          rt.trackText("FINAL CLASH!");
        }
        if (phase === "finished" && winner) {
          rt.trackText(winner.name + " WINS!");
          rt.trackText("Comment CYAN or MAGENTA!");
        }
        return;
      }

      // Deep high-contrast obsidian-indigo cosmos backdrop
      var bg = ctx.createRadialGradient(cx, cy - 60, 60, cx, cy, H * 0.78);
      bg.addColorStop(0.0, "#120a33");
      bg.addColorStop(0.46, "#07061a");
      bg.addColorStop(1.0, "#020208");
      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, W, H);

      // Dual neon ambient side nebulas for expanded palette contrast
      var nebL = ctx.createRadialGradient(cx - 280, cy, 20, cx - 280, cy, 560);
      nebL.addColorStop(0, "rgba(0, 245, 255, 0.13)");
      nebL.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = nebL;
      ctx.fillRect(0, 0, W, H);

      var nebR = ctx.createRadialGradient(cx + 280, cy, 20, cx + 280, cy, 560);
      nebR.addColorStop(0, "rgba(255, 46, 151, 0.13)");
      nebR.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = nebR;
      ctx.fillRect(0, 0, W, H);

      Core.drawStarfield(ctx, stars, tReal);

      var sh = rt.particles.getShake();
      ctx.save();
      // Clip playfield strictly below Top HUD so dynamic 80%+ camera zoom never covers header pills
      ctx.beginPath();
      ctx.rect(0, hudBottom - 16, W, H - hudBottom + 16);
      ctx.clip();

      ctx.translate(camFocusX + sh.x, camFocusY + sh.y);
      ctx.scale(camZoom, camZoom);
      ctx.translate(-camFocusX, -camFocusY);

      // Offscreen comet trail buffer (matching ring_escape neon trail depth)
      if (rt.trail) {
        rt.trail.fade(0.16);
        var tc = rt.trail.ctx;
        if (tc && phase === "dueling") {
          tc.save();
          tc.globalCompositeOperation = "lighter";
          for (var tri = 0; tri < orbs.length; tri++) {
            var to = orbs[tri];
            tc.shadowColor = to.color;
            tc.shadowBlur = 18;
            tc.fillStyle = Core.hexToRgba(to.color, 0.36);
            tc.beginPath();
            tc.arc(to.x, to.y, Math.min(to.r * 0.65, 52), 0, Math.PI * 2);
            tc.fill();
          }
          tc.restore();
        }
        rt.trail.composite(ctx, 0.82);
      }

      // Glowing high-contrast circular duel ring + additive white inner core
      ctx.save();
      var ringGrad = ctx.createLinearGradient(cx - arenaR, cy, cx + arenaR, cy);
      ringGrad.addColorStop(0.0, "#00f5ff");
      ringGrad.addColorStop(0.35, "#38bdf8");
      ringGrad.addColorStop(0.65, "#c084fc");
      ringGrad.addColorStop(1.0, "#ff2e97");
      ctx.shadowColor = arenaFlash > 0.25 ? "#ffffff" : "#818cf8";
      ctx.shadowBlur = 30 + arenaFlash * 22;
      ctx.strokeStyle = arenaFlash > 0.58 ? "#ffffff" : ringGrad;
      ctx.lineWidth = 13;
      ctx.beginPath();
      ctx.arc(cx, cy, arenaR, 0, Math.PI * 2);
      ctx.stroke();

      // Darker inner arena fill for vivid neon pop
      ctx.shadowBlur = 0;
      ctx.fillStyle = "rgba(3, 5, 16, 0.72)";
      ctx.fill();

      // Crisp additive white inner ring highlight (matching ring_escape)
      ctx.globalCompositeOperation = "lighter";
      ctx.strokeStyle = "rgba(255,255,255,0.58)";
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.arc(cx, cy, arenaR, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();

      // Subtle proximity energy arc right before orb-vs-orb clash
      if (phase === "dueling") {
        var pdx = orbB.x - orbA.x;
        var pdy = orbB.y - orbA.y;
        var pDist = Math.hypot(pdx, pdy);
        var thresh = (orbA.r + orbB.r) * 1.42;
        if (pDist < thresh && pDist > 1) {
          var prox = 1 - Core.clamp((pDist - (orbA.r + orbB.r)) / (thresh - (orbA.r + orbB.r)), 0, 1);
          ctx.save();
          ctx.globalCompositeOperation = "lighter";
          ctx.globalAlpha = prox * 0.55;
          var arcGrad = ctx.createLinearGradient(orbA.x, orbA.y, orbB.x, orbB.y);
          arcGrad.addColorStop(0, orbA.color);
          arcGrad.addColorStop(0.5, "#fef08a");
          arcGrad.addColorStop(1, orbB.color);
          ctx.strokeStyle = arcGrad;
          ctx.lineWidth = 4 + prox * 6;
          ctx.beginPath();
          ctx.moveTo(orbA.x, orbA.y);
          ctx.lineTo(orbB.x, orbB.y);
          ctx.stroke();
          ctx.restore();
        }
      }

      // Draw both orbs (loser shatters on climax)
      if (phase === "dueling") {
        drawOrb(ctx, orbA);
        drawOrb(ctx, orbB);
      } else if (winner) {
        drawOrb(ctx, winner);
      }

      // Electric clash starburst flare on orb-vs-orb impacts
      if (clashFlare > 0.02) {
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        var flR = 135 * (1.25 - clashFlare * 0.35);
        var flGrad = ctx.createRadialGradient(clashX, clashY, 2, clashX, clashY, flR);
        flGrad.addColorStop(0.0, Core.hexToRgba("#ffffff", clashFlare * 0.92));
        flGrad.addColorStop(0.32, Core.hexToRgba("#fef08a", clashFlare * 0.65));
        flGrad.addColorStop(0.68, Core.hexToRgba(clashColor, clashFlare * 0.32));
        flGrad.addColorStop(1.0, "rgba(0,0,0,0)");
        ctx.fillStyle = flGrad;
        ctx.beginPath();
        ctx.arc(clashX, clashY, flR, 0, Math.PI * 2);
        ctx.fill();

        // Crossed starburst light rays
        ctx.strokeStyle = Core.hexToRgba("#ffffff", clashFlare * 0.85);
        ctx.lineWidth = 4 * clashFlare;
        ctx.lineCap = "round";
        var rayLen = flR * 0.92;
        ctx.beginPath();
        ctx.moveTo(clashX - rayLen, clashY);
        ctx.lineTo(clashX + rayLen, clashY);
        ctx.moveTo(clashX, clashY - rayLen);
        ctx.lineTo(clashX, clashY + rayLen);
        ctx.stroke();
        ctx.restore();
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

      // Dual size comparison meters with live neon progress fills
      var pA = Math.round(orbPct(orbA));
      var pB = Math.round(orbPct(orbB));
      rt.drawPill(ctx, 74, 240, 444, 128, "rgba(4, 22, 36, 0.88)", "#00f5ff", 28, "#00f5ff", pA >= pB ? 26 : 12);
      if (pA > 0) {
        rt.drawPill(ctx, 90, 344, Math.max(18, (412 * pA) / 100), 12, "#00f5ff", null, 6, "#00f5ff", 10);
      }
      rt.drawGlowText(ctx, "CYAN", 296, 272, {
        font: "900 30px " + Core.FONT_UI,
        fill: "#a5f3fc",
      });
      rt.drawGlowText(ctx, pA + "%", 296, 318, {
        font: "900 46px " + Core.FONT_DISPLAY,
        fill: "#ffffff",
        glow: "#00f5ff",
        blur: 18,
      });

      rt.drawPill(ctx, 562, 240, 444, 128, "rgba(38, 6, 28, 0.88)", "#ff2e97", 28, "#ff2e97", pB > pA ? 26 : 12);
      if (pB > 0) {
        rt.drawPill(ctx, 578, 344, Math.max(18, (412 * pB) / 100), 12, "#ff2e97", null, 6, "#ff2e97", 10);
      }
      rt.drawGlowText(ctx, "MAGENTA", 784, 272, {
        font: "900 30px " + Core.FONT_UI,
        fill: "#fbcfe8",
      });
      rt.drawGlowText(ctx, pB + "%", 784, 318, {
        font: "900 46px " + Core.FONT_DISPLAY,
        fill: "#ffffff",
        glow: "#ff2e97",
        blur: 18,
      });

      // FINAL CLASH! pulsing tension banner at >= 85%
      if (phase === "dueling" && Math.max(pA, pB) >= 85) {
        var pulseA = 0.76 + 0.24 * Math.sin(tReal * 14);
        ctx.save();
        ctx.globalAlpha = pulseA;
        rt.drawPill(ctx, cx - 220, H - 235, 440, 80, "rgba(34, 10, 46, 0.88)", "#fde047", 40, "#f59e0b", 28);
        rt.drawGlowText(ctx, "FINAL CLASH!", cx, H - 195, {
          font: "900 44px " + Core.FONT_DISPLAY,
          fill: "#fef08a",
          glow: "#f59e0b",
          blur: 22,
        });
        ctx.restore();
      }

      // Climax banner
      if (phase === "finished" && winner) {
        var fade = Core.clamp(holdTimer / 0.35, 0, 1);
        ctx.save();
        ctx.globalAlpha = fade;
        rt.drawPill(ctx, cx - 420, cy - 170, 840, 340, "rgba(6, 8, 26, 0.94)", winner.color, 40, winner.color, 40);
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
          camZoom: Number(camZoom.toFixed(3)),
          maxCamZoom: Number(maxCamZoom.toFixed(3)),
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
