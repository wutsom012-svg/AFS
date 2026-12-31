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

    // Shared exponential wall HP curve calibrated for 100% pure collision-driven damage:
    // - damagePerHit = teamPower / visibleBallCount (ZERO continuous time-based HP drain)
    // - Walls 1..14 grow gently with 3^k so Right (1 -> x3 each wall) visibly chunks every wall
    //   on real bounces while Left (2.5M constant) rockets ahead through early walls.
    // - Walls 15..30 scale into the multi-million range so Left slows down while Right's x3 power
    //   explodes past 2.5M and overtakes Gold dramatically at Wall 29 or 30!
    var hpScale = Number(p.hpScale || 1.0);
    var wallMaxHp = [];
    for (var wi = 0; wi < WALL_COUNT; wi++) {
      var base;
      if (wi <= 13) {
        // Walls 1..14: 4 -> ~3.85M
        base = 3.6 * Math.pow(2.90, wi) * hpScale;
      } else {
        // Walls 15..30: ~3.2M -> ~27M (Gold cruises to Wall 28-29, slows on boss walls 28-30 as 3X overtakes at Wall 29-30)
        var tailIdx = wi - 14; // 0..15
        base = (3150000 * Math.pow(1.072, tailIdx) + (wi >= 27 ? 3600000 * Math.pow(wi - 26, 1.75) : 0)) * hpScale;
      }
      wallMaxHp.push(Math.max(4, Math.round(base)));
    }

    var GRAVITY = 1520;
    var leftPowerScale = Number(p.leftPowerScale || p.leftDpsFactor || 1.0);
    var rightPowerScale = Number(p.rightPowerScale || p.rightDpsFactor || 1.0);

    // Logical ball power vs visual balls (smooth gravity-driven physics bouncing inside each chamber)
    function makeSide(isRight) {
      var balls = [];
      var initVis = isRight ? 1 : 60;
      var x0 = isRight ? rightX0 : leftX0;
      var x1 = isRight ? rightX1 : leftX1;
      for (var i = 0; i < initVis; i++) {
        var bx = isRight
          ? ((x0 + x1) * 0.5 + (rt.physRng() - 0.5) * 90)
          : (x0 + 26 + rt.physRng() * (chamberW - 52));
        var by = chamberTop + 55 + rt.physRng() * 145;
        var spX = (rt.physRng() * 2 - 1) * (isRight ? 210 : 320);
        var spY = 120 + rt.physRng() * 180;
        balls.push({
          x: bx,
          y: by,
          vx: spX,
          vy: spY,
          r: isRight ? 11.5 : 6.4,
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
          recoilY: 0,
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
        lastHitAudioT: -1,
      };
    }

    var left = makeSide(false);
    var right = makeSide(true);
    var stars = Core.createStarfield(rt.fxRng, 90, W, H, ["#fef08a", "#67e8f9", "#ffffff"]);

    // Exact visual ball count for Walls 1..5 (1, 3, 9, 27, 81), then smooth cap at 180 crisp additive balls
    function targetRightVisualBalls(cleared) {
      if (cleared <= 4) {
        return Math.round(Math.pow(3, cleared));
      }
      return Math.min(180, 81 + (cleared - 4) * 14);
    }

    function syncRightBalls() {
      var target = targetRightVisualBalls(right.wallsCleared);
      var newR = target > 80 ? 5.6 : (target > 24 ? 7.2 : (target > 8 ? 8.8 : 10.6));
      for (var bi = 0; bi < right.balls.length; bi++) {
        right.balls[bi].r = newR;
      }
      var activeWall = right.wallsCleared < WALL_COUNT ? right.walls[right.wallsCleared] : null;
      var spawnBaseY = activeWall ? (activeWall.yWorld - 115) : (chamberTop + 120);
      while (right.balls.length < target) {
        var spX = (rt.physRng() * 2 - 1) * 320;
        var spY = 60 + rt.physRng() * 210;
        right.balls.push({
          x: right.x0 + 28 + rt.physRng() * (chamberW - 56),
          y: spawnBaseY + (rt.physRng() - 0.5) * 84,
          vx: spX,
          vy: spY,
          r: newR,
        });
      }
    }

    var tReal = 0;
    var phase = "racing"; // racing | finished
    var holdTimer = 0;
    var climaxTime = null;
    var winner = null;
    var overtakeWall = null;
    var rightWasBehind = false;
    var totalImpacts = 0;
    var passiveDrainEvents = 0;
    var lastConfettiT = -1;
    var endChordStep = 0;

    function breakActiveWall(side, curW, wallTopWorld) {
      curW.hp = 0;
      curW.alive = false;
      curW.recoilY = 0;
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

    function updateSide(side, dt) {
      if (side.wallsCleared >= WALL_COUNT) return;
      var curW = side.walls[side.wallsCleared];
      var camTarget = Math.max(0, curW.yWorld - (chamberTop + 310));
      side.camY = Core.lerp(side.camY, camTarget, Math.min(1, dt * 11));

      if (curW.flash > 0) curW.flash = Math.max(0, curW.flash - dt * 7.5);
      if (curW.recoilY > 0) {
        curW.recoilY *= Math.pow(0.0004, dt);
        if (curW.recoilY < 0.05) curW.recoilY = 0;
      }

      var wallTopWorld = curW.yWorld;
      var ceilingWorld = side.camY + chamberTop + 14;
      var visibleBallCount = Math.max(1, side.balls.length);
      var teamPower = side.logicalCount * (side.isRight ? rightPowerScale : leftPowerScale);
      var damagePerHit = teamPower / visibleBallCount;
      var hitThisStep = 0;
      var wallBroken = false;
      var hpBefore = curW.hp;

      for (var i = 0; i < side.balls.length; i++) {
        var b = side.balls[i];
        // Pure gravity downward onto wallTopWorld
        b.vy += GRAVITY * dt;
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
          b.vy = Math.max(110, Math.abs(b.vy) * 0.85);
        }

        // Physical ball-to-wall collision ONLY: HP decreases strictly on exact impact
        if (!wallBroken && b.y + b.r >= wallTopWorld) {
          b.y = wallTopWorld - b.r - 0.5;
          var minBounce = visibleBallCount <= 9 ? 310 : 280;
          var maxBounce = visibleBallCount <= 9 ? 385 : 540;
          var bounceJitter = visibleBallCount <= 9 ? (0.94 + rt.physRng() * 0.12) : (0.76 + rt.physRng() * 0.48);
          var bounceVy = Core.clamp(Math.abs(b.vy) * 0.88 * bounceJitter, minBounce, maxBounce);
          b.vy = -bounceVy;
          b.vx = Core.clamp(b.vx + (rt.physRng() - 0.5) * 140, -480, 480);

          hitThisStep++;
          totalImpacts++;

          // Exact collision HP chunk, border flash, 2-3px recoil nudge, and contact sparks
          curW.hp = Math.max(0, curW.hp - damagePerHit);
          curW.flash = 1.0;
          curW.recoilY = Core.clamp(Math.max(curW.recoilY, 2.2) + 0.5, 2.0, 3.0);

          var contactY = wallTopWorld - side.camY + curW.recoilY;
          if (!rt.headless && rt.particles.sparks.length < 380) {
            rt.particles.burstSparks(
              b.x,
              contactY,
              side.color,
              visibleBallCount <= 9 ? 8 : 4,
              110,
              360,
              0.28
            );
          }

          // Sync harmonic hit audio directly to this exact collision frame
          var minGap = visibleBallCount <= 9
            ? 0.04
            : Core.lerp(0.088, 0.036, side.wallsCleared / WALL_COUNT);
          if (tReal - side.lastHitAudioT >= minGap) {
            side.lastHitAudioT = tReal;
            var woodFreq = side.isRight
              ? 490 + side.wallsCleared * 28
              : 330 + side.wallsCleared * 11;
            rt.emitEvent({
              t: tReal,
              type: "woodblock",
              instrument: "woodblock_rimshot",
              freq: woodFreq,
              dur: 0.085,
              gain: side.isRight ? 0.21 : 0.14,
              pan: side.isRight ? 0.72 : 0.28,
              meta: {
                side: side.isRight ? "right" : "left",
                wall: side.wallsCleared + 1,
                impactX: Math.round(b.x),
              },
            });
          }

          if (curW.hp <= 0) {
            wallBroken = true;
            breakActiveWall(side, curW, wallTopWorld);
          }
        }

        var sp = Math.sqrt(b.vx * b.vx + b.vy * b.vy) || 1;
        if (sp > 1100) {
          b.vx = (b.vx / sp) * 1100;
          b.vy = (b.vy / sp) * 1100;
        }
        rt.telemetry.maxSpeedObserved = Math.max(rt.telemetry.maxSpeedObserved, Math.min(sp, 1100));
      }

      // Guard telemetry: verify zero HP change ever occurs without a physical impact
      if (hitThisStep === 0 && curW.hp !== hpBefore) {
        passiveDrainEvents++;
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
        var wy = wl.yWorld - side.camY + (wl.recoilY || 0);
        if (wy + wallH < chamberTop - 20 || wy > chamberBot + 20) continue;
        var ratio = Core.clamp(wl.hp / wl.maxHp, 0, 1);
        var isFront = wi === side.wallsCleared;

        var wx = side.x0 + 18;
        var ww = chamberW - 36;
        ctx.save();
        Core.roundRectPath(ctx, wx, wy, ww, wallH, 12);
        if (isFront) {
          ctx.shadowColor = wl.flash > 0.2 ? "#ffffff" : side.color;
          ctx.shadowBlur = wl.flash > 0.2 ? 26 : 18;
        }
        ctx.fillStyle = wl.flash > 0.35 ? "rgba(30, 38, 54, 0.94)" : "rgba(10, 14, 24, 0.90)";
        ctx.fill();
        ctx.strokeStyle = wl.flash > 0.25 ? "#ffffff" : side.color;
        ctx.lineWidth = isFront ? (wl.flash > 0.25 ? 4.5 : 3.5) : 2;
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
          passiveDrainEvents: passiveDrainEvents,
          collisionDriven: true,
          hudViolations: rt.telemetry.hudViolations,
          wallViolations: rt.telemetry.wallViolations,
          floorViolations: rt.telemetry.floorViolations,
          maxSpeedObserved: Number(rt.telemetry.maxSpeedObserved.toFixed(2)),
          texts: rt.getTexts(),
          watermark: rt.getWatermarkState(),
          climaxValid: (
            phase === "finished" &&
            winner === "3X" &&
            passiveDrainEvents === 0 &&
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
