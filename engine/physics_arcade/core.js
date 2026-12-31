/* Deterministic Canvas2D core for Mode 08 Viral Physics Arcade (100% English, @wureqphysics) */
(function (root) {
  "use strict";

  var FONT_DISPLAY = '"Montserrat", "Inter", "Liberation Sans", "DejaVu Sans", sans-serif';
  var FONT_UI = '"Inter", "Montserrat", "Liberation Sans", "DejaVu Sans", sans-serif';
  var WATERMARK_TEXT = "@wureqphysics";
  var WATERMARK_OPACITY = 0.25;
  var WATERMARK_COLORS = [
    "#7dd3fc", // pastel sky cyan
    "#f9a8d4", // pastel pink
    "#6ee7b7", // pastel mint
    "#fde047", // pastel butter yellow
    "#c4b5fd", // pastel lavender
    "#fdba74", // pastel peach
  ];

  var MIDI_MELODIES = {
    interstellar_am: [
      69, 76, 72, 76, 71, 76, 72, 76,
      69, 76, 74, 76, 72, 76, 71, 76,
      67, 74, 71, 74, 69, 76, 72, 76,
      65, 72, 69, 72, 64, 71, 68, 76,
      69, 72, 76, 81, 79, 76, 72, 76,
      74, 77, 81, 84, 83, 81, 79, 76,
    ],
    canon_d: [
      74, 78, 81, 86, 73, 76, 81, 85,
      71, 74, 78, 83, 69, 73, 78, 81,
      67, 71, 74, 79, 66, 69, 74, 78,
      67, 71, 74, 79, 69, 73, 76, 81,
      78, 81, 86, 85, 83, 81, 79, 78,
      79, 81, 83, 86, 85, 81, 76, 81,
    ],
    bells_motif: [
      76, 75, 76, 71, 76, 75, 76, 71,
      79, 78, 76, 74, 76, 74, 72, 71,
      76, 75, 76, 71, 83, 81, 79, 78,
      76, 78, 79, 83, 84, 83, 81, 79,
      76, 79, 83, 88, 87, 86, 83, 81,
    ],
    crystal_waltz: [
      72, 76, 79, 84, 79, 76,
      71, 74, 79, 83, 79, 74,
      69, 72, 76, 81, 76, 72,
      67, 71, 74, 79, 74, 71,
      65, 69, 72, 77, 72, 69,
      67, 72, 76, 79, 76, 72,
      69, 74, 77, 81, 77, 74,
      71, 74, 79, 83, 86, 88,
    ],
  };

  var MELODY_KEYS = ["interstellar_am", "canon_d", "bells_motif", "crystal_waltz"];

  function createRng(seed) {
    var a = (seed >>> 0) || 1;
    return function () {
      a = (a + 0x6d2b79f5) >>> 0;
      var t = a;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function clamp(v, lo, hi) {
    return v < lo ? lo : v > hi ? hi : v;
  }

  function lerp(a, b, t) {
    return a + (b - a) * t;
  }

  function normalizeAngle(a) {
    var twoPi = Math.PI * 2;
    var r = a % twoPi;
    return r < 0 ? r + twoPi : r;
  }

  function angleDiff(a, b) {
    var d = normalizeAngle(a - b);
    if (d > Math.PI) d -= Math.PI * 2;
    return d;
  }

  function midiToHz(midi) {
    return 440 * Math.pow(2, (Number(midi) - 69) / 12);
  }

  function formatCompact(n) {
    var v = Math.max(0, Number(n) || 0);
    if (v >= 1e12) return (v / 1e12).toFixed(2) + "T";
    if (v >= 1e9) return (v / 1e9).toFixed(2) + "B";
    if (v >= 1e6) return (v / 1e6).toFixed(v >= 1e7 ? 1 : 2) + "M";
    if (v >= 1e4) return (v / 1e3).toFixed(1) + "K";
    if (v >= 1e3) return Math.round(v).toLocaleString("en-US");
    return String(Math.ceil(v));
  }

  function formatInt(n) {
    return Math.round(Math.max(0, Number(n) || 0)).toLocaleString("en-US");
  }

  function formatClock(sec) {
    var s = Math.max(0, Number(sec) || 0);
    var whole = Math.floor(s);
    var mins = Math.floor(whole / 60);
    var rem = whole % 60;
    return mins + ":" + (rem < 10 ? "0" + rem : String(rem));
  }

  function formatClockTenths(sec) {
    var s = Math.max(0, Number(sec) || 0);
    var mins = Math.floor(s / 60);
    var rem = s - mins * 60;
    return mins + ":" + (rem < 10 ? "0" : "") + rem.toFixed(2);
  }

  function hslToHex(h, s, l) {
    h = ((h % 360) + 360) % 360;
    s = clamp(s, 0, 100) / 100;
    l = clamp(l, 0, 100) / 100;
    var c = (1 - Math.abs(2 * l - 1)) * s;
    var x = c * (1 - Math.abs(((h / 60) % 2) - 1));
    var m = l - c / 2;
    var r = 0, g = 0, b = 0;
    if (h < 60) { r = c; g = x; }
    else if (h < 120) { r = x; g = c; }
    else if (h < 180) { g = c; b = x; }
    else if (h < 240) { g = x; b = c; }
    else if (h < 300) { r = x; b = c; }
    else { r = c; b = x; }
    var toHex = function (v) {
      var n = Math.round((v + m) * 255);
      return (n < 16 ? "0" : "") + clamp(n, 0, 255).toString(16);
    };
    return "#" + toHex(r) + toHex(g) + toHex(b);
  }

  function hexToRgba(hex, alpha) {
    var h = String(hex || "#ffffff").replace("#", "");
    if (h.length === 3) {
      h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    }
    var r = parseInt(h.slice(0, 2), 16) || 0;
    var g = parseInt(h.slice(2, 4), 16) || 0;
    var b = parseInt(h.slice(4, 6), 16) || 0;
    return "rgba(" + r + "," + g + "," + b + "," + clamp(alpha, 0, 1).toFixed(3) + ")";
  }

  function roundRectPath(ctx, x, y, w, h, r) {
    var rad = Math.max(0, Math.min(r, w * 0.5, h * 0.5));
    ctx.beginPath();
    ctx.moveTo(x + rad, y);
    ctx.arcTo(x + w, y, x + w, y + h, rad);
    ctx.arcTo(x + w, y + h, x, y + h, rad);
    ctx.arcTo(x, y + h, x, y, rad);
    ctx.arcTo(x, y, x + w, y, rad);
    ctx.closePath();
  }

  function createTrailBuffer(width, height, headless) {
    if (headless || typeof document === "undefined" || !document.createElement) {
      return null;
    }
    var cv = document.createElement("canvas");
    cv.width = width;
    cv.height = height;
    var g = cv.getContext("2d");
    return {
      canvas: cv,
      ctx: g,
      width: width,
      height: height,
      fade: function (alpha) {
        if (!g) return;
        g.save();
        g.globalCompositeOperation = "destination-out";
        g.fillStyle = "rgba(0,0,0," + clamp(alpha, 0.01, 1) + ")";
        g.fillRect(0, 0, width, height);
        g.restore();
      },
      clear: function () {
        if (!g) return;
        g.clearRect(0, 0, width, height);
      },
      composite: function (mainCtx, globalAlpha) {
        if (!g) return;
        mainCtx.save();
        mainCtx.globalCompositeOperation = "lighter";
        mainCtx.globalAlpha = globalAlpha == null ? 0.92 : globalAlpha;
        mainCtx.drawImage(cv, 0, 0);
        mainCtx.restore();
      },
    };
  }

  function createStarfield(rng, count, width, height, palette) {
    var stars = [];
    for (var i = 0; i < count; i++) {
      stars.push({
        x: rng() * width,
        y: rng() * height,
        r: 0.7 + rng() * 2.1,
        baseAlpha: 0.18 + rng() * 0.62,
        speed: 0.7 + rng() * 2.2,
        phase: rng() * Math.PI * 2,
        color: palette[Math.floor(rng() * palette.length)] || "#ffffff",
      });
    }
    return stars;
  }

  function drawStarfield(ctx, stars, t) {
    if (!stars || !stars.length) return;
    ctx.save();
    for (var i = 0; i < stars.length; i++) {
      var s = stars[i];
      var tw = 0.55 + 0.45 * Math.sin(t * s.speed + s.phase);
      ctx.globalAlpha = s.baseAlpha * tw;
      ctx.fillStyle = s.color;
      ctx.beginPath();
      ctx.arc(s.x, s.y, s.r, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  function createParticleSystem(fxRng) {
    var sparks = [];
    var shards = [];
    var shockwaves = [];
    var confetti = [];
    var shakeMag = 0;

    return {
      sparks: sparks,
      shards: shards,
      shockwaves: shockwaves,
      confetti: confetti,
      addShake: function (amount) {
        shakeMag = Math.min(22, Math.max(shakeMag, amount));
      },
      getShake: function () {
        if (shakeMag < 0.15) return { x: 0, y: 0 };
        return {
          x: (fxRng() * 2 - 1) * shakeMag,
          y: (fxRng() * 2 - 1) * shakeMag,
        };
      },
      burstSparks: function (x, y, color, count, speedMin, speedMax, lifeMax) {
        var n = Math.min(count || 12, 48);
        for (var i = 0; i < n; i++) {
          if (sparks.length > 420) sparks.shift();
          var ang = fxRng() * Math.PI * 2;
          var sp = lerp(speedMin || 120, speedMax || 520, fxRng());
          var life = lerp(0.22, lifeMax || 0.62, fxRng());
          sparks.push({
            x: x,
            y: y,
            px: x,
            py: y,
            vx: Math.cos(ang) * sp,
            vy: Math.sin(ang) * sp,
            life: life,
            maxLife: life,
            size: 2.2 + fxRng() * 3.8,
            color: i % 4 === 0 ? "#ffffff" : color,
          });
        }
      },
      shatterRing: function (cx, cy, radius, gapStart, gapWidth, color, thickness, shardCount) {
        var n = Math.min(shardCount || 26, 40);
        var arcStart = gapStart + gapWidth;
        var arcSpan = Math.max(0.2, Math.PI * 2 - gapWidth);
        for (var i = 0; i < n; i++) {
          if (shards.length > 260) shards.shift();
          var f0 = i / n;
          var f1 = (i + 0.85) / n;
          var a0 = arcStart + arcSpan * f0;
          var a1 = arcStart + arcSpan * f1;
          var am = (a0 + a1) * 0.5;
          var radialSp = 150 + fxRng() * 340;
          shards.push({
            cx: cx,
            cy: cy,
            ox: 0,
            oy: 0,
            r: radius,
            a0: a0,
            a1: a1,
            vx: Math.cos(am) * radialSp + (fxRng() - 0.5) * 90,
            vy: Math.sin(am) * radialSp + (fxRng() - 0.5) * 90 - 40,
            rot: 0,
            vrot: (fxRng() - 0.5) * 3.2,
            life: 0.72 + fxRng() * 0.55,
            maxLife: 1.25,
            thickness: Math.max(2.5, thickness || 6),
            color: color,
          });
        }
        shockwaves.push({
          x: cx,
          y: cy,
          r: radius,
          maxR: radius + 120,
          life: 0.42,
          maxLife: 0.42,
          color: color,
          width: Math.max(4, (thickness || 6) * 1.4),
        });
      },
      addShockwave: function (x, y, startR, maxR, color, width, dur) {
        if (shockwaves.length > 24) shockwaves.shift();
        shockwaves.push({
          x: x,
          y: y,
          r: startR,
          maxR: maxR,
          life: dur || 0.36,
          maxLife: dur || 0.36,
          color: color,
          width: width || 5,
        });
      },
      burstConfetti: function (cx, cy, colors, count, spread) {
        var n = Math.min(count || 120, 220);
        for (var i = 0; i < n; i++) {
          if (confetti.length > 280) confetti.shift();
          var ang = -Math.PI * 0.5 + (fxRng() - 0.5) * (spread || Math.PI * 1.4);
          var sp = 220 + fxRng() * 760;
          confetti.push({
            x: cx + (fxRng() - 0.5) * 80,
            y: cy + (fxRng() - 0.5) * 40,
            vx: Math.cos(ang) * sp,
            vy: Math.sin(ang) * sp - 120,
            w: 8 + fxRng() * 12,
            h: 5 + fxRng() * 8,
            rot: fxRng() * Math.PI * 2,
            vrot: (fxRng() - 0.5) * 11,
            life: 2.2 + fxRng() * 1.8,
            maxLife: 4.0,
            color: colors[Math.floor(fxRng() * colors.length)] || "#ffffff",
          });
        }
      },
      update: function (dt) {
        shakeMag *= Math.pow(0.015, dt);
        if (shakeMag < 0.08) shakeMag = 0;
        var i;
        for (i = sparks.length - 1; i >= 0; i--) {
          var sp = sparks[i];
          sp.px = sp.x;
          sp.py = sp.y;
          sp.vy += 420 * dt;
          sp.vx *= Math.pow(0.45, dt);
          sp.x += sp.vx * dt;
          sp.y += sp.vy * dt;
          sp.life -= dt;
          if (sp.life <= 0) sparks.splice(i, 1);
        }
        for (i = shards.length - 1; i >= 0; i--) {
          var sh = shards[i];
          sh.vy += 520 * dt;
          sh.ox += sh.vx * dt;
          sh.oy += sh.vy * dt;
          sh.rot += sh.vrot * dt;
          sh.life -= dt;
          if (sh.life <= 0) shards.splice(i, 1);
        }
        for (i = shockwaves.length - 1; i >= 0; i--) {
          var sw = shockwaves[i];
          sw.life -= dt;
          var p = 1 - clamp(sw.life / sw.maxLife, 0, 1);
          sw.r = lerp(sw.r, sw.maxR, Math.min(1, dt * 8 + p * 0.1));
          if (sw.life <= 0) shockwaves.splice(i, 1);
        }
        for (i = confetti.length - 1; i >= 0; i--) {
          var cf = confetti[i];
          cf.vy += 560 * dt;
          cf.vx *= Math.pow(0.55, dt);
          cf.x += cf.vx * dt;
          cf.y += cf.vy * dt;
          cf.rot += cf.vrot * dt;
          cf.life -= dt;
          if (cf.life <= 0) confetti.splice(i, 1);
        }
      },
      draw: function (ctx) {
        var i;
        ctx.save();
        ctx.globalCompositeOperation = "lighter";

        for (i = 0; i < shockwaves.length; i++) {
          var sw = shockwaves[i];
          var sa = clamp(sw.life / sw.maxLife, 0, 1);
          ctx.globalAlpha = sa * 0.78;
          ctx.strokeStyle = sw.color;
          ctx.lineWidth = Math.max(1.5, sw.width * sa);
          ctx.beginPath();
          ctx.arc(sw.x, sw.y, sw.r, 0, Math.PI * 2);
          ctx.stroke();
        }

        for (i = 0; i < shards.length; i++) {
          var sh = shards[i];
          var sha = clamp(sh.life / 0.85, 0, 1);
          ctx.save();
          ctx.globalAlpha = sha * 0.9;
          ctx.translate(sh.cx + sh.ox, sh.cy + sh.oy);
          ctx.rotate(sh.rot);
          ctx.strokeStyle = sh.color;
          ctx.lineWidth = sh.thickness * (0.5 + 0.5 * sha);
          ctx.lineCap = "round";
          ctx.beginPath();
          ctx.arc(0, 0, sh.r, sh.a0, sh.a1);
          ctx.stroke();
          ctx.restore();
        }

        for (i = 0; i < sparks.length; i++) {
          var sp = sparks[i];
          var pa = clamp(sp.life / sp.maxLife, 0, 1);
          ctx.globalAlpha = pa;
          ctx.strokeStyle = sp.color;
          ctx.lineWidth = Math.max(1.5, sp.size * pa);
          ctx.lineCap = "round";
          ctx.beginPath();
          ctx.moveTo(sp.px, sp.py);
          ctx.lineTo(sp.x, sp.y);
          ctx.stroke();
        }
        ctx.restore();

        if (confetti.length) {
          ctx.save();
          for (i = 0; i < confetti.length; i++) {
            var cf = confetti[i];
            var ca = clamp(cf.life / 0.9, 0, 1);
            ctx.save();
            ctx.globalAlpha = ca;
            ctx.translate(cf.x, cf.y);
            ctx.rotate(cf.rot);
            ctx.fillStyle = cf.color;
            ctx.fillRect(-cf.w * 0.5, -cf.h * 0.5, cf.w, cf.h);
            ctx.restore();
          }
          ctx.restore();
        }
      },
    };
  }

  function createWatermarkState(width, height, seed, wmOpt) {
    var opt = wmOpt || {};
    var text = String(opt.handle || opt.text || WATERMARK_TEXT).trim() || WATERMARK_TEXT;
    var hasLogo = Boolean(opt.logo_data_uri || opt.logoDataUri || opt.has_logo || opt.hasLogo);
    var scaleW = Number(opt.scale_width || opt.scaleWidth || 0);
    var w = hasLogo
      ? clamp(Math.round(scaleW || 170), 64, 260)
      : Math.min(260, Math.max(180, Math.round(width * 0.22)));
    var h;
    if (hasLogo) {
      var lw = Number(opt.logo_width || opt.logoWidth || 0);
      var lh = Number(opt.logo_height || opt.logoHeight || 0);
      h = lw > 0 && lh > 0 ? clamp(Math.round(w * (lh / lw)), 32, 260) : Math.round(w * 0.45);
    } else {
      h = Math.min(60, Math.max(46, Math.round(w * 0.30)));
    }
    var padX = 16;
    var padY = 16;
    var minX = padX;
    var maxX = Math.max(minX, width - padX - w);
    var minY = padY;
    var maxY = Math.max(minY, height - padY - h);

    // Separate deterministic RNG so watermark never perturbs physics RNG streams
    var wmRng = createRng(((seed >>> 0) ^ 0x51f15e3d) >>> 0);
    var startX = lerp(minX + (maxX - minX) * 0.18, minX + (maxX - minX) * 0.82, wmRng());
    var startY = lerp(minY + (maxY - minY) * 0.24, minY + (maxY - minY) * 0.72, wmRng());

    // Gentle diagonal speed strictly within 85-110 px/s (default ~96 px/s)
    var speed = clamp(Number(opt.speed_px_s || opt.speed || 96), 85, 110);
    var opacity = clamp(Number(opt.opacity != null ? opt.opacity : WATERMARK_OPACITY), 0.10, 0.45);
    var angleDeg = 34 + wmRng() * 14; // non-45 deg diagonal avoids trapped 2-point loops
    var angle = angleDeg * (Math.PI / 180);
    var signX = wmRng() < 0.5 ? 1 : -1;
    var signY = wmRng() < 0.5 ? 1 : -1;
    var colorIndex = Math.floor(wmRng() * WATERMARK_COLORS.length);

    return {
      text: text,
      x: clamp(startX, minX, maxX),
      y: clamp(startY, minY, maxY),
      w: w,
      h: h,
      vx: Math.cos(angle) * speed * signX,
      vy: Math.sin(angle) * speed * signY,
      speed: speed,
      opacity: opacity,
      shadow: opt.shadow !== false,
      hasLogo: hasLogo,
      logoDataUri: String(opt.logo_data_uri || opt.logoDataUri || ""),
      logoImage: null,
      tintedCache: {},
      colorIndex: colorIndex,
      color: WATERMARK_COLORS[colorIndex],
      bounces: 0,
      lastBounceSide: null,
      minX: minX,
      maxX: maxX,
      minY: minY,
      maxY: maxY,
    };
  }

  function stepWatermark(wm, dt) {
    if (!wm || !(dt > 0)) return wm;
    var d = Math.min(dt, 0.25);
    wm.x += wm.vx * d;
    wm.y += wm.vy * d;

    var bounced = false;
    if (wm.x <= wm.minX) {
      wm.x = wm.minX + (wm.minX - wm.x);
      wm.vx = Math.abs(wm.vx);
      wm.lastBounceSide = "left";
      bounced = true;
    } else if (wm.x >= wm.maxX) {
      wm.x = wm.maxX - (wm.x - wm.maxX);
      wm.vx = -Math.abs(wm.vx);
      wm.lastBounceSide = "right";
      bounced = true;
    }

    if (wm.y <= wm.minY) {
      wm.y = wm.minY + (wm.minY - wm.y);
      wm.vy = Math.abs(wm.vy);
      wm.lastBounceSide = "top";
      bounced = true;
    } else if (wm.y >= wm.maxY) {
      wm.y = wm.maxY - (wm.y - wm.maxY);
      wm.vy = -Math.abs(wm.vy);
      wm.lastBounceSide = "bottom";
      bounced = true;
    }

    wm.x = clamp(wm.x, wm.minX, wm.maxX);
    wm.y = clamp(wm.y, wm.minY, wm.maxY);

    if (bounced) {
      wm.bounces += 1;
      wm.colorIndex = (wm.colorIndex + 1) % WATERMARK_COLORS.length;
      wm.color = WATERMARK_COLORS[wm.colorIndex];
    }
    return wm;
  }

  function snapshotWatermark(wm) {
    return {
      text: wm.text,
      kind: wm.hasLogo ? "png" : "text_fallback",
      hasLogo: Boolean(wm.hasLogo),
      logoLoaded: Boolean(wm.logoImage && wm.logoImage.complete && wm.logoImage.naturalWidth > 0),
      x: Number(wm.x.toFixed(2)),
      y: Number(wm.y.toFixed(2)),
      w: wm.w,
      h: wm.h,
      vx: Number(wm.vx.toFixed(2)),
      vy: Number(wm.vy.toFixed(2)),
      speed: Number(Math.hypot(wm.vx, wm.vy).toFixed(2)),
      opacity: wm.opacity,
      color: wm.color,
      colorIndex: wm.colorIndex,
      bounces: wm.bounces,
      lastBounceSide: wm.lastBounceSide,
      minX: wm.minX,
      maxX: wm.maxX,
      minY: wm.minY,
      maxY: wm.maxY,
    };
  }

  function getTintedLogoCanvas(wm, col) {
    if (!wm || !wm.logoImage || typeof document === "undefined" || !document.createElement) {
      return null;
    }
    var key = String(col || "#ffffff");
    if (wm.tintedCache && wm.tintedCache[key]) {
      return wm.tintedCache[key];
    }
    var cw = Math.max(1, Math.round(wm.w));
    var ch = Math.max(1, Math.round(wm.h));
    var cv = document.createElement("canvas");
    cv.width = cw;
    cv.height = ch;
    var g = cv.getContext("2d");
    if (!g) return null;
    g.drawImage(wm.logoImage, 0, 0, cw, ch);
    g.globalCompositeOperation = "source-atop";
    g.fillStyle = hexToRgba(key, 0.24);
    g.fillRect(0, 0, cw, ch);
    g.globalCompositeOperation = "source-over";
    if (!wm.tintedCache) wm.tintedCache = {};
    wm.tintedCache[key] = cv;
    return cv;
  }

  function createRuntime(opts) {
    var mode = String((opts && opts.mode) || "arcade");
    var width = Number((opts && opts.width) || 1080);
    var height = Number((opts && opts.height) || 1920);
    var fps = Number((opts && opts.fps) || 60);
    var seed = ((opts && opts.seed) >>> 0) || 1;
    var headless = Boolean(opts && opts.headless);
    var wmOpt = (opts && opts.watermark) || null;

    var events = [];
    var textSet = {};
    var textList = [];

    function trackText(txt) {
      var s = String(txt == null ? "" : txt);
      if (s && !textSet[s]) {
        textSet[s] = true;
        textList.push(s);
      }
      return s;
    }

    var telemetry = {
      hudViolations: 0,
      wallViolations: 0,
      floorViolations: 0,
      maxSpeedObserved: 0,
    };

    var physRng = createRng(seed);
    var fxRng = createRng((seed ^ 0x9e3779b9) >>> 0);
    var trail = createTrailBuffer(width, height, headless);
    var particles = createParticleSystem(fxRng);
    var watermark = createWatermarkState(width, height, seed, wmOpt);

    return {
      mode: mode,
      width: width,
      height: height,
      fps: fps,
      seed: seed,
      headless: headless,
      physRng: physRng,
      fxRng: fxRng,
      trail: trail,
      particles: particles,
      watermark: watermark,
      events: events,
      telemetry: telemetry,
      trackText: trackText,
      getTexts: function () {
        return textList.slice();
      },
      setWatermarkImage: function (img) {
        if (!img) return;
        watermark.logoImage = img;
        watermark.hasLogo = true;
        watermark.tintedCache = {};
        if (img.naturalWidth > 0 && img.naturalHeight > 0) {
          var targetW = watermark.w || 170;
          watermark.h = clamp(Math.round(targetW * (img.naturalHeight / img.naturalWidth)), 32, 260);
          watermark.maxX = Math.max(watermark.minX, width - 16 - watermark.w);
          watermark.maxY = Math.max(watermark.minY, height - 16 - watermark.h);
          watermark.x = clamp(watermark.x, watermark.minX, watermark.maxX);
          watermark.y = clamp(watermark.y, watermark.minY, watermark.maxY);
        }
      },
      updateWatermark: function (dt) {
        stepWatermark(watermark, dt);
        return snapshotWatermark(watermark);
      },
      getWatermarkState: function () {
        return snapshotWatermark(watermark);
      },
      emitEvent: function (ev) {
        events.push({
          t: Number((ev.t || 0).toFixed(5)),
          type: String(ev.type || "note"),
          instrument: String(ev.instrument || "piano_glock"),
          midi: typeof ev.midi === "number" ? ev.midi : null,
          freq: Number((ev.freq || (typeof ev.midi === "number" ? midiToHz(ev.midi) : 523.25)).toFixed(2)),
          dur: Number((ev.dur || 0.28).toFixed(3)),
          gain: Number(clamp(ev.gain == null ? 0.22 : ev.gain, 0.02, 0.9).toFixed(3)),
          pan: Number(clamp(ev.pan == null ? 0.5 : ev.pan, 0.05, 0.95).toFixed(3)),
          meta: ev.meta || null,
        });
      },
      drawGlowText: function (ctx, text, x, y, opt) {
        var o = opt || {};
        var s = trackText(text);
        if (headless || !ctx) return;
        ctx.save();
        ctx.font = o.font || "800 48px " + FONT_DISPLAY;
        ctx.textAlign = o.align || "center";
        ctx.textBaseline = o.baseline || "middle";
        if (o.glow && o.blur !== 0) {
          ctx.shadowColor = o.glow;
          ctx.shadowBlur = o.blur == null ? 22 : o.blur;
        } else if (o.shadow) {
          ctx.shadowColor = o.shadow;
          ctx.shadowBlur = o.blur == null ? 10 : o.blur;
          ctx.shadowOffsetY = o.shadowOffsetY == null ? 4 : o.shadowOffsetY;
        }
        if (o.stroke && o.strokeWidth) {
          ctx.lineWidth = o.strokeWidth;
          ctx.strokeStyle = o.stroke;
          ctx.lineJoin = "round";
          if (o.maxWidth) ctx.strokeText(s, x, y, o.maxWidth);
          else ctx.strokeText(s, x, y);
        }
        ctx.fillStyle = o.fill || "#ffffff";
        if (o.maxWidth) ctx.fillText(s, x, y, o.maxWidth);
        else ctx.fillText(s, x, y);
        ctx.restore();
      },
      drawPill: function (ctx, x, y, w, h, fill, border, radius, glowColor, glowBlur) {
        if (headless || !ctx) return;
        ctx.save();
        roundRectPath(ctx, x, y, w, h, radius == null ? h * 0.5 : radius);
        if (glowColor) {
          ctx.shadowColor = glowColor;
          ctx.shadowBlur = glowBlur == null ? 18 : glowBlur;
        }
        ctx.fillStyle = fill || "rgba(8, 16, 28, 0.78)";
        ctx.fill();
        if (border) {
          ctx.shadowBlur = 0;
          ctx.lineWidth = 2.5;
          ctx.strokeStyle = border;
          ctx.stroke();
        }
        ctx.restore();
      },
      drawWatermark: function (ctx, optDt) {
        var wm = watermark;
        trackText(wm.text || WATERMARK_TEXT);
        if (optDt != null) {
          stepWatermark(wm, optDt);
        }
        if (headless || !ctx) return;

        var col = wm.color || WATERMARK_COLORS[0];

        // PNG DVD-bouncing logo when assets/watermarks/08.png is loaded
        if (wm.logoImage && wm.logoImage.complete && wm.logoImage.naturalWidth > 0) {
          var tinted = getTintedLogoCanvas(wm, col);
          ctx.save();
          ctx.globalAlpha = clamp(wm.opacity, 0.15, 0.40);
          ctx.shadowColor = col;
          ctx.shadowBlur = 14;
          ctx.drawImage(tinted || wm.logoImage, wm.x, wm.y, wm.w, wm.h);
          ctx.restore();
          return;
        }

        // Seamless fallback: Retro TV / DVD screensaver rounded @wureqphysics badge
        var cx = wm.x + wm.w * 0.5;
        var cy = wm.y + wm.h * 0.5;

        ctx.save();
        ctx.globalAlpha = clamp(wm.opacity, 0.22, 0.28);

        roundRectPath(ctx, wm.x, wm.y, wm.w, wm.h, wm.h * 0.42);
        ctx.fillStyle = hexToRgba(col, 0.14);
        ctx.fill();
        ctx.shadowColor = col;
        ctx.shadowBlur = 12;
        ctx.lineWidth = 2.5;
        ctx.strokeStyle = col;
        ctx.stroke();

        ctx.font = "800 26px " + FONT_DISPLAY;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillStyle = col;
        ctx.fillText(wm.text || WATERMARK_TEXT, cx, cy + 1, Math.max(80, wm.w - 20));

        ctx.restore();
      },
    };
  }

  var api = {
    FONT_DISPLAY: FONT_DISPLAY,
    FONT_UI: FONT_UI,
    WATERMARK_TEXT: WATERMARK_TEXT,
    WATERMARK_OPACITY: WATERMARK_OPACITY,
    WATERMARK_COLORS: WATERMARK_COLORS,
    MIDI_MELODIES: MIDI_MELODIES,
    MELODY_KEYS: MELODY_KEYS,
    createRng: createRng,
    clamp: clamp,
    lerp: lerp,
    normalizeAngle: normalizeAngle,
    angleDiff: angleDiff,
    midiToHz: midiToHz,
    formatCompact: formatCompact,
    formatInt: formatInt,
    formatClock: formatClock,
    formatClockTenths: formatClockTenths,
    hslToHex: hslToHex,
    hexToRgba: hexToRgba,
    roundRectPath: roundRectPath,
    createTrailBuffer: createTrailBuffer,
    createStarfield: createStarfield,
    drawStarfield: drawStarfield,
    createParticleSystem: createParticleSystem,
    createWatermarkState: createWatermarkState,
    stepWatermark: stepWatermark,
    createRuntime: createRuntime,
    themes: {},
    registerTheme: function (name, factory) {
      api.themes[name] = factory;
    },
  };

  root.PhysicsArcadeCore = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : this);
