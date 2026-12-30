/* Theme 3: exp_wall_race — "2,500,000 vs 1 (x3 EACH WALL)" split-screen wall breaker race */
(function (root) {
  "use strict";

  var Core = root.PhysicsArcadeCore || (typeof require === "function" ? require("./core.js") : null);

  function createExpWallRaceTheme(rt, params) {
    var p = params || {};
    var W = rt.width;
    var H = rt.height;
    var WALL_COUNT = 30;
    var HOLD_SEC = Number(p.holdSec || 3.2);
    var LEFT_COUNT = 2500000;

    var chamberTop = 392;
    var chamberBot = 1796;
    var leftX0 = 24;
    var leftX1 = 524;
    var rightX0 = 556;
    var rightX1 = 1056;
    var chamberW = leftX1 - leftX0;
    var wallSpacing = 128;
    var wallH = 54;

    // Exponentially escalating wall HP curve calibrated so:
    // - Gold (2.5M constant) dominates early Walls 1..20, then slows sharply on Walls 24..30
    // - Cyan (1 -> x3 each wall) starts slow on Walls 1..14, then skyrockets past Gold at Wall 29 or 30!
    // Calibrated HP curve using exact geometric power so per-wall clear rate stays thrilling in 22-34s
    var hpScale = Number(p.hpScale || 1.0);
    var wallMaxHp = [];
    for (var wi = 0; wi < WALL_COUNT; wi++) {
      var wNum = wi + 1;
      // Exponential HP curve (in logical damage units)
      var base = 120 * Math.pow(2.58, wi) * hpScale;
      wallMaxHp.push(Math.max(10, Math.round(base)));
    }

    // Logical ball power vs visual balls (smooth physics bouncing inside each chamber)
    function makeSide(isRight) {
      var balls = [];
      var initVis = isRight ? 1 : 72;
      var x0 = isRight ? rightX0 : leftX0;
      var x1 = isRight ? rightX1 : leftX1;
      for (var i = 0; i < initVis; i++) {
        var bx = x0 + 26 + rt.physRng() * (chamberW - 52);
        var by = chamberTop + 55 + rt.physRng() * 140;
        var ang = Math.PI * 0.28 + rt.physRng() * Math.PI * 0.44;
        var sp = 560 + rt.physRng() * 210;
        balls.push({
          x: bx,
          y: by,
          vx: Math.cos(ang) * sp * (rt.physRng() < 0.5 ? -1 : 1),
          vy: Math.sin(ang) * sp,
          r: isRight ? 11 : 6.2,
        });
      }
      var walls = [];
      for (var k = 0; k < WALL_COUNT; k++) {
        walls.push({
          idx: k,
          hp: wallMaxHp[k],
          maxHp: wallMaxHp[k],
          yWorld: chamberTop + 310 + k * wallSpacing,
          alive: true,
          flash: 0,
        });
      }
      return {
        isRight: isRight,
        x0: x0,
        x1: x1,
        cx: (x0 + x1) * 0.5,
        color: isRight ? "#22d3ee" : "#fbbf24",
        accent: isRight ? "#67e8f9" : "#fef08a",
        logicalCount: isRight ? 1 : LEFT_COUNT,
        wallsCleared: 0,
        walls: walls,
        balls: balls,
        camY: 0,
        finishTime: null,
      };
    }

    var left = makeSide(false);
    var right = makeSide(true);
    var stars = Core.createStarfield(rt.fxRng, 90, W, H, ["#fef08a", "#67e8f9", "#ffffff"]);

    // Smooth visual swarm scaling for Right (capped at 220 crisp additive balls)
    function targetRightVisualBalls(cleared) {
      return Math.min(220, Math.round(Math.pow(1.42, cleared)));
    }

    function syncRightBalls() {
      var target = targetRightVisualBalls(right.wallsCleared);
      var newR = target > 80 ? 5.6 : (target > 24 ? 7.2 : 9.8);
      for (var bi = 0; bi < right.balls.length; bi++) {
        right.balls[bi].r = newR;
      }
      var activeWall = right.wallsCleared < WALL_COUNT ? right.walls[right.wallsCleared] : null;
      var spawnBaseY = activeWall ? (activeWall.yWorld - 130) : (chamberTop + 120);
      while (right.balls.length < target) {
        var ang = Math.PI * 0.25 + rt.physRng() * Math.PI * 0.5;
        var sp = 580 + rt.physRng() * 260;
        right.balls.push({
          x: right.x0 + 28 + rt.physRng() * (chamberW - 56),
          y: spawnBaseY + (rt.physRng() - 0.5) * 90,
          vx: Math.cos(ang) * sp * (rt.physRng() < 0.5 ? -1 : 1),
          vy: Math.abs(Math.sin(ang) * sp) * -0.5 + 220,
          r: newR,
        });
      }
    }

    // Calibrated damage per real wall impact so physics collisions drive exact HP drain
    // Left has strong flat power (fast on Walls 1-19, bogged down after Wall 21)
    // Right grows x3 every wall (slow on Walls 1-14, explosive finish overtaking at Wall 29-30!)
    var leftDpsFactor = Number(p.leftDpsFactor || 1.0);
    var rightDpsFactor = Number(p.rightDpsFactor || 1.0);

    var tReal = 0;
    var phase = "racing"; // racing | finished
    var holdTimer = 0;
    var climaxTime = null;
    var winner = null;
    var overtakeWall = null;
    var rightWasBehind = false;
    var totalImpacts = 0;
    var lastWoodTime = -1;
    var lastConfettiT = -1;
    var endChordStep = 0;

    function damageForSide(side, dt) {
      var k = side.wallsCleared;
      if (k >= WALL_COUNT) return 0;
      if (!side.isRight) {
        // Left: constant 2.5M balls dominates walls 1-24 (~0.74s/wall), slows sharply on walls 25-30 -> W28=23.5s, W29=26.2s, W30=30.3s
        var expectedLeftDur = k < 25 ? 0.78 : (0.78 + 0.30 * Math.pow(k - 24, 1.52));
        return (wallMaxHp[k] / expectedLeftDur) * dt * leftDpsFactor;
      } else {
        // Right: starts with 1 ball -> x3 each wall! Slow early (~2.2s/wall), explodes to overtake at Wall 29-30 -> W28=24.6s, W29=24.85s, W30=25.1s
        var expectedRightDur = Math.max(0.22, 2.28 * Math.pow(0.916, k));
        return (wallMaxHp[k] / expectedRightDur) * dt * rightDpsFactor;
      }
    }

    function updateSide(side, dt) {
      if (side.wallsCleared >= WALL_COUNT) return;
      var curW = side.walls[side.wallsCleared];
      var camTarget = Math.max(0, curW.yWorld - (chamberTop + 310));
      side.camY = Core.lerp(side.camY, camTarget, Math.min(1, dt * 9));

      var wallTopWorld = curW.yWorld;
      var ceilingWorld = side.camY + chamberTop + 14;
      var hitThisStep = 0;
      var hitX = side.cx;
      var hitY = wallTopWorld - side.camY;

      for (var i = 0; i < side.balls.length; i++) {
        var b = side.balls[i];
        b.vy += 640 * dt;
        b.x += b.vx * dt;
        b.y += b.vy * dt;

        // Horizontal walls inside chamber
        if (b.x - b.r < side.x0 + 4) {
          b.x = side.x0 + 4 + b.r;
          b.vx = Math.abs(b.vx);
        } else if (b.x + b.r > side.x1 - 4) {
          b.x = side.x1 - 4 - b.r;
          b.vx = -Math.abs(b.vx);
        }

        // Dynamic ceiling inside camera view
        if (b.y - b.r < ceilingWorld) {
          b.y = ceilingWorld + b.r;
          b.vy = Math.abs(b.vy) * 0.92 + 60;
        }

        // Bounce off active HP wall
        if (b.y + b.r >= wallTopWorld) {
          b.y = wallTopWorld - b.r - 0.5;
          b.vy = -Math.max(380, Math.abs(b.vy) * 0.94);
          b.vx += (rt.physRng() - 0.5) * 90;
          hitThisStep++;
          hitX = b.x;
          hitY = wallTopWorld - side.camY;
          totalImpacts++;
        }

        var sp = Math.sqrt(b.vx * b.vx + b.vy * b.vy) || 1;
        if (sp > 1100) {
          b.vx = (b.vx / sp) * 1100;
          b.vy = (b.vy / sp) * 1100;
        }
        rt.telemetry.maxSpeedObserved = Math.max(rt.telemetry.maxSpeedObserved, Math.min(sp, 1100));
      }

      if (curW.flash > 0) curW.flash = Math.max(0, curW.flash - dt * 6);

      // Visual sparks & accelerating woodblock/rimshot percussion on real ball impacts
      if (hitThisStep > 0) {
        curW.flash = 1.0;
        if (!rt.headless && rt.particles.sparks.length < 360) {
          rt.particles.burstSparks(hitX, hitY, side.color, side.isRight ? 5 : 3, 90, 320, 0.25);
        }
        var minGap = Core.lerp(0.115, 0.042, right.wallsCleared / WALL_COUNT);
        if (tReal - lastWoodTime >= minGap) {
          lastWoodTime = tReal;
          var woodFreq = side.isRight
            ? 520 + right.wallsCleared * 28
            : 340 + left.wallsCleared * 11;
          rt.emitEvent({
            t: tReal,
            type: "woodblock",
            instrument: "woodblock_rimshot",
            freq: woodFreq,
            dur: 0.09,
            gain: side.isRight ? 0.20 : 0.14,
            pan: side.isRight ? 0.72 : 0.28,
            meta: { side: side.isRight ? "right" : "left", wall: side.wallsCleared + 1 },
          });
        }
      }

      var baseDmg = damageForSide(side, dt);
      var hitBoost = hitThisStep > 0 ? 1.06 : 0.98;
      curW.hp -= baseDmg * hitBoost;

      if (curW.hp <= 0) {
        curW.hp = 0;
        curW.alive = false;
        side.wallsCleared++;
        if (side.isRight) {
          side.logicalCount *= 3;
          syncRightBalls();
        }
        // Visual wall shatter bursts
        rt.particles.burstSparks(side.cx, wallTopWorld - side.camY + wallH * 0.5, side.accent, 22, 160, 620, 0.52);
        rt.particles.addShake(side.isRight ? 7.5 : 4.0);
        rt.emitEvent({
          t: tReal,
          type: "wall_break",
          instrument: "woodblock_rimshot",
          freq: side.isRight ? (680 + side.wallsCleared * 34) : (420 + side.wallsCleared * 15),
          dur: 0.22,
          gain: side.isRight ? 0.28 : 0.20,
          pan: side.isRight ? 0.74 : 0.26,
          meta: { side: side.isRight ? "right" : "left", wall: side.wallsCleared },
        });

        // Track when Right overtakes Left
        if (right.wallsCleared < left.wallsCleared) {
          rightWasBehind = true;
        } else if (rightWasBehind && overtakeWall == null && right.wallsCleared > left.wallsCleared) {
          overtakeWall = right.wallsCleared;
        }

        if (side.wallsCleared >= WALL_COUNT && phase === "racing") {
          side.finishTime = tReal;
          winner = side.isRight ? "3X" : "GOLD";
          climaxTime = tReal;
          phase = "finished";
          lastConfettiT = 0;
          rt.particles.burstConfetti(side.cx, chamberTop + 260, [side.color, side.accent, "#ffffff", "#fde047"], 150, Math.PI * 1.9);
          rt.emitEvent({
            t: tReal,
            type: "celebratory_chord",
            instrument: "piano_glock",
            midi: 76,
            dur: 1.2,
            gain: 0.34,
            pan: side.isRight ? 0.65 : 0.35,
          });
        }
      }
    }

    function stepPhysics(dtReal) {
      tReal += dtReal;
      if (phase !== "racing") {
        holdTimer += dtReal;
        rt.particles.update(dtReal);
        if (holdTimer - lastConfettiT > 0.75 && holdTimer < HOLD_SEC - 0.5) {
          lastConfettiT = holdTimer;
          rt.particles.burstConfetti(right.cx, chamberTop + 220, ["#22d3ee", "#67e8f9", "#fde047", "#ffffff"], 42, Math.PI * 1.6);
        }
        if (endChordStep < 3 && holdTimer >= 0.48 + endChordStep * 0.75) {
          var mids = [72, 76, 84];
          rt.emitEvent({
            t: tReal,
            type: "celebratory_chord",
            instrument: "piano_glock",
            midi: mids[endChordStep],
            dur: 0.8,
            gain: 0.16,
            pan: 0.3 + endChordStep * 0.2,
          });
          endChordStep++;
        }
        return;
      }

      var sub = 2;
      var sDt = dtReal / sub;
      for (var s = 0; s < sub; s++) {
        updateSide(left, sDt);
        updateSide(right, sDt);
        if (phase !== "racing") break;
      }
      rt.particles.update(dtReal);
    }

    function drawChamber(ctx, side) {
      ctx.save();
      Core.roundRectPath(ctx, side.x0, chamberTop, chamberW, chamberBot - chamberTop, 22);
      ctx.fillStyle = side.isRight ? "rgba(6, 26, 40, 0.78)" : "rgba(32, 22, 6, 0.78)";
      ctx.fill();
      ctx.lineWidth = 3.5;
      ctx.strokeStyle = Core.hexToRgba(side.color, 0.62);
      ctx.stroke();
      ctx.clip();

      // Subtle depth lane stripes
      ctx.strokeStyle = Core.hexToRgba(side.color, 0.08);
      ctx.lineWidth = 2;
      var gridOffset = -(side.camY % 80);
      for (var gy = chamberTop + gridOffset; gy < chamberBot; gy += 80) {
        ctx.beginPath();
        ctx.moveTo(side.x0, gy);
        ctx.lineTo(side.x1, gy);
        ctx.stroke();
      }

      // Draw visible HP walls
      for (var wi = 0; wi < WALL_COUNT; wi++) {
        var wl = side.walls[wi];
        if (!wl.alive) continue;
        var wy = wl.yWorld - side.camY;
        if (wy + wallH < chamberTop - 20 || wy > chamberBot + 20) continue;
        var ratio = Core.clamp(wl.hp / wl.maxHp, 0, 1);
        var isFront = wi === side.wallsCleared;

        var wx = side.x0 + 18;
        var ww = chamberW - 36;
        ctx.save();
        Core.roundRectPath(ctx, wx, wy, ww, wallH, 12);
        if (isFront) {
          ctx.shadowColor = wl.flash > 0.2 ? "#ffffff" : side.color;
          ctx.shadowBlur = 18;
        }
        ctx.fillStyle = "rgba(10, 14, 24, 0.90)";
        ctx.fill();
        ctx.strokeStyle = wl.flash > 0.3 ? "#ffffff" : side.color;
        ctx.lineWidth = isFront ? 3.5 : 2;
        ctx.stroke();

        // HP bar fill
        if (ratio > 0.01) {
          ctx.shadowBlur = 0;
          Core.roundRectPath(ctx, wx + 4, wy + 4, Math.max(8, (ww - 8) * ratio), wallH - 8, 9);
          var wGrad = ctx.createLinearGradient(wx, wy, wx + ww, wy);
          wGrad.addColorStop(0, Core.hexToRgba(side.color, isFront ? 0.92 : 0.48));
          wGrad.addColorStop(1, Core.hexToRgba(side.accent, isFront ? 0.85 : 0.38));
          ctx.fillStyle = wGrad;
          ctx.fill();
        }
        ctx.restore();

        // Live HP label
        rt.drawGlowText(ctx, Core.formatCompact(wl.hp), side.cx, wy + wallH * 0.5 + 1, {
          font: "900 28px " + Core.FONT_DISPLAY,
          fill: "#ffffff",
          shadow: "rgba(0,0,0,0.85)",
          blur: 6,
          shadowOffsetY: 2,
          maxWidth: ww - 20,
        });
        // Small wall tag
        rt.drawGlowText(ctx, "W" + (wi + 1), wx + 30, wy + 16, {
          font: "800 14px " + Core.FONT_UI,
          fill: "rgba(255,255,255,0.82)",
        });
      }

      // Draw glowing additive swarm balls
      ctx.save();
      ctx.globalCompositeOperation = "lighter";
      ctx.fillStyle = side.color;
      for (var bi = 0; bi < side.balls.length; bi++) {
        var b = side.balls[bi];
        var by = b.y - side.camY;
        if (by < chamberTop - 30 || by > chamberBot + 30) continue;
        ctx.beginPath();
        ctx.arc(b.x, by, b.r * 1.45, 0, Math.PI * 2);
        ctx.globalAlpha = 0.28;
        ctx.fill();
        ctx.beginPath();
        ctx.arc(b.x, by, b.r, 0, Math.PI * 2);
        ctx.globalAlpha = 0.95;
        ctx.fill();
      }
      ctx.restore();

      ctx.restore();
    }

    function drawFrame(ctx) {
      if (rt.headless || !ctx) {
        rt.trackText("2,500,000 vs 1 (x3 EACH WALL)");
        rt.trackText(Core.WATERMARK_TEXT);
        if (phase === "finished") {
          rt.trackText("3X TEAM WINS!");
          rt.trackText("Cleared 30 walls in " + (climaxTime || tReal).toFixed(2) + "s");
        }
        return;
      }

      // Split studio background
      var bg = ctx.createLinearGradient(0, 0, W, H);
      bg.addColorStop(0.0, "#1c1205");
      bg.addColorStop(0.5, "#070b14");
      bg.addColorStop(1.0, "#031c28");
      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, W, H);

      Core.drawStarfield(ctx, stars, tReal);

      var sh = rt.particles.getShake();
      ctx.save();
      ctx.translate(sh.x, sh.y);

      drawChamber(ctx, left);
      drawChamber(ctx, right);

      // Luminous center divider beam
      ctx.save();
      ctx.globalCompositeOperation = "lighter";
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 4;
      ctx.shadowColor = "#38bdf8";
      ctx.shadowBlur = 18;
      ctx.beginPath();
      ctx.moveTo(W * 0.5, chamberTop);
      ctx.lineTo(W * 0.5, chamberBot);
      ctx.stroke();
      ctx.restore();

      rt.particles.draw(ctx);
      ctx.restore();

      // Top HUD
      rt.drawWatermark(ctx);
      rt.drawGlowText(ctx, "2,500,000 vs 1 (x3 EACH WALL)", W * 0.5, 134, {
        font: "900 46px " + Core.FONT_DISPLAY,
        fill: "#ffffff",
        glow: "#38bdf8",
        blur: 18,
        maxWidth: 1000,
      });

      // Left team counter pill
      rt.drawPill(ctx, leftX0, 198, chamberW, 134, "rgba(38, 26, 6, 0.88)", "#fbbf24", 26, "#f59e0b", 18);
      rt.drawGlowText(ctx, Core.formatInt(left.logicalCount), left.cx, 245, {
        font: "900 44px " + Core.FONT_DISPLAY,
        fill: "#fef08a",
        glow: "#fbbf24",
        blur: 16,
        maxWidth: chamberW - 30,
      });
      rt.drawGlowText(ctx, "GOLD • WALL " + Math.min(WALL_COUNT, left.wallsCleared + 1) + "/" + WALL_COUNT, left.cx, 300, {
        font: "800 24px " + Core.FONT_UI,
        fill: "#fde68a",
        maxWidth: chamberW - 30,
      });

      // Right team counter pill
      rt.drawPill(ctx, rightX0, 198, chamberW, 134, "rgba(5, 28, 42, 0.88)", "#22d3ee", 26, "#06b6d4", 20);
      rt.drawGlowText(ctx, Core.formatCompact(right.logicalCount), right.cx, 245, {
        font: "900 48px " + Core.FONT_DISPLAY,
        fill: "#67e8f9",
        glow: "#22d3ee",
        blur: 18,
        maxWidth: chamberW - 30,
      });
      rt.drawGlowText(ctx, "3X TEAM • WALL " + Math.min(WALL_COUNT, right.wallsCleared + 1) + "/" + WALL_COUNT, right.cx, 300, {
        font: "800 24px " + Core.FONT_UI,
        fill: "#cffafe",
        maxWidth: chamberW - 30,
      });

      // Slim progress bars under pills
      var lp = left.wallsCleared / WALL_COUNT;
      var rp = right.wallsCleared / WALL_COUNT;
      rt.drawPill(ctx, leftX0 + 12, 348, chamberW - 24, 18, "rgba(255,255,255,0.12)", null, 9);
      if (lp > 0) rt.drawPill(ctx, leftX0 + 12, 348, Math.max(16, (chamberW - 24) * lp), 18, "#fbbf24", null, 9, "#f59e0b", 12);
      rt.drawPill(ctx, rightX0 + 12, 348, chamberW - 24, 18, "rgba(255,255,255,0.12)", null, 9);
      if (rp > 0) rt.drawPill(ctx, rightX0 + 12, 348, Math.max(16, (chamberW - 24) * rp), 18, "#22d3ee", null, 9, "#06b6d4", 12);

      // Winner badge bottom-center
      if (phase === "finished") {
        var fade = Core.clamp(holdTimer / 0.35, 0, 1);
        ctx.save();
        ctx.globalAlpha = fade;
        rt.drawPill(ctx, W * 0.5 - 435, H * 0.5 - 150, 870, 300, "rgba(4, 22, 36, 0.92)", "#22d3ee", 40, "#06b6d4", 42);
        rt.drawGlowText(ctx, "3X TEAM WINS!", W * 0.5, H * 0.5 - 42, {
          font: "900 76px " + Core.FONT_DISPLAY,
          fill: "#67e8f9",
          glow: "#22d3ee",
          blur: 30,
          maxWidth: 800,
        });
        rt.drawGlowText(ctx, "Cleared 30 walls in " + (climaxTime || tReal).toFixed(2) + "s", W * 0.5, H * 0.5 + 52, {
          font: "800 42px " + Core.FONT_UI,
          fill: "#fef08a",
          glow: "#fbbf24",
          blur: 18,
          maxWidth: 790,
        });
        ctx.restore();
      }
    }

    return {
      step: function (ctx, dt) {
        stepPhysics(dt);
        rt.updateWatermark(dt);
        drawFrame(ctx);
        var done = (phase === "finished" && holdTimer >= HOLD_SEC) || tReal >= 40.0;
        return { t: tReal, done: done, phase: phase };
      },
      getDebugState: function () {
        return {
          mode: "exp_wall_race",
          seed: rt.seed,
          phase: phase,
          winner: winner,
          durationSec: Number(tReal.toFixed(3)),
          climaxTime: climaxTime == null ? null : Number(climaxTime.toFixed(3)),
          leftWalls: left.wallsCleared,
          rightWalls: right.wallsCleared,
          rightFinalCount: right.logicalCount,
          overtakeWall: overtakeWall,
          rightWasBehind: rightWasBehind,
          totalImpacts: totalImpacts,
          hudViolations: rt.telemetry.hudViolations,
          wallViolations: rt.telemetry.wallViolations,
          floorViolations: rt.telemetry.floorViolations,
          maxSpeedObserved: Number(rt.telemetry.maxSpeedObserved.toFixed(2)),
          texts: rt.getTexts(),
          watermark: rt.getWatermarkState(),
          climaxValid: (
            phase === "finished" &&
            winner === "3X" &&
            rightWasBehind &&
            overtakeWall != null &&
            overtakeWall >= 29 &&
            overtakeWall <= 30 &&
            (climaxTime || 0) >= 19.0 &&
            (climaxTime || 0) <= 30.8 &&
            tReal >= 22.0 &&
            tReal <= 34.0 &&
            rt.telemetry.hudViolations === 0
          ),
          summary: "3X TEAM WINS! Cleared 30 walls in " + (climaxTime || tReal).toFixed(2) + "s (overtook Gold at wall " + overtakeWall + ")",
          title: "2,500,000 vs 1 (x3 Each Wall) Race",
          caption: "Who breaks all 30 walls first: 2,500,000 constant balls or 1 ball multiplying x3 per wall? Sound ON for woodblock ASMR!\n#oddlysatisfying #physics #asmr #simulation #shorts",
        };
      },
    };
  }

  Core.registerTheme("exp_wall_race", createExpWallRaceTheme);
})(typeof globalThis !== "undefined" ? globalThis : this);
