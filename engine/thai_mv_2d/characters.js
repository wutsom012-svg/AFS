/* Mode 11 — Warm Minimalist 2D Flat-Vector Storybook Characters & Companion Animals */
(function (root) {
  "use strict";

  var HAIR_STYLES_A = ["short_soft", "parted_soft", "messy_cute"];
  var HAIR_STYLES_B = ["bob_warm", "ponytail_flow", "long_wave"];
  var OUTFIT_PALETTES = [
    { aTop: "#334155", aBottom: "#1E293B", aScarf: "#FB7185", bTop: "#FEF3C7", bBottom: "#78350F", bScarf: "#F43F5E" },
    { aTop: "#3F3F5E", aBottom: "#23233A", aScarf: "#FBBF24", bTop: "#FDE2E4", bBottom: "#6D4C5D", bScarf: "#F59E0B" },
    { aTop: "#2B4C59", aBottom: "#1B2E36", aScarf: "#F87171", bTop: "#E0F2FE", bBottom: "#3B556E", bScarf: "#FB923C" },
    { aTop: "#4A3B5C", aBottom: "#271F33", aScarf: "#FDE047", bTop: "#FFF1F2", bBottom: "#6B4255", bScarf: "#FB7185" },
  ];
  var ANIMALS = ["cat", "bird", "fish", "penguin"];

  function createRng(seed) {
    var a = (Number(seed) >>> 0) || 1337;
    return function () {
      a = (a + 0x6d2b79f5) >>> 0;
      var t = a;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function deriveVariation(seed) {
    var rng = createRng((seed ^ 0x4b1d2c9f) >>> 0);
    var outfit = OUTFIT_PALETTES[Math.floor(rng() * OUTFIT_PALETTES.length)];
    return {
      hairA: HAIR_STYLES_A[Math.floor(rng() * HAIR_STYLES_A.length)],
      hairB: HAIR_STYLES_B[Math.floor(rng() * HAIR_STYLES_B.length)],
      outfit: outfit,
      animal: ANIMALS[Math.floor(rng() * ANIMALS.length)],
      hairColorA: rng() < 0.5 ? "#2B211E" : "#3B2B23",
      hairColorB: rng() < 0.5 ? "#3A2622" : "#4A312A",
      starDensity: 26 + Math.floor(rng() * 18),
      cloudOffset: Math.round(rng() * 240),
    };
  }

  function isBlinking(t, offset) {
    var period = 3.8;
    var phase = (t + (offset || 0)) % period;
    return phase > period - 0.14;
  }

  function renderPersonSvg(opts) {
    var x = opts.x || 0;
    var y = opts.y || 0;
    var scale = opts.scale == null ? 1.0 : opts.scale;
    var facing = opts.facing == null ? 1 : opts.facing;
    var role = opts.role || "A";
    var t = opts.t || 0;
    var pose = opts.pose || "holding_hands";
    var vari = opts.variation;
    var skin = "#FFE5D4";
    var blush = "#FCA5A5";
    var hairCol = role === "A" ? vari.hairColorA : vari.hairColorB;
    var topCol = role === "A" ? vari.outfit.aTop : vari.outfit.bTop;
    var botCol = role === "A" ? vari.outfit.aBottom : vari.outfit.bBottom;
    var scarfCol = role === "A" ? vari.outfit.aScarf : vari.outfit.bScarf;
    var hairStyle = role === "A" ? vari.hairA : vari.hairB;

    var breatheY = Math.sin(t * 2.2 + (role === "A" ? 0 : 1.1)) * 2.8;
    var walkPhase = pose === "walking" ? Math.sin(t * 5.2 + (role === "A" ? 0 : Math.PI)) : 0;
    var headTilt = pose === "looking_up_moon" ? -14 : (Math.sin(t * 1.4 + (role === "A" ? 0 : 2)) * 2.5);
    var blink = isBlinking(t, role === "A" ? 0.4 : 1.9);
    var scarfWave1 = Math.sin(t * 3.1 + (role === "A" ? 0 : 0.9)) * 12;
    var scarfWave2 = Math.cos(t * 2.4 + (role === "A" ? 0.5 : 1.7)) * 16;

    var legsSvg = "";
    if (pose === "sitting_bench") {
      legsSvg =
        '<path d="M -16 86 L -18 134 L -6 134 L -2 90 Z" fill="' + botCol + '" />' +
        '<path d="M 4 86 L 12 134 L 24 134 L 18 90 Z" fill="' + botCol + '" />' +
        '<ellipse cx="-12" cy="138" rx="11" ry="6" fill="#2A2433" />' +
        '<ellipse cx="18" cy="138" rx="11" ry="6" fill="#2A2433" />';
    } else {
      var lOff = walkPhase * 12;
      var rOff = -walkPhase * 12;
      legsSvg =
        '<path d="M -16 88 L ' + (-18 + lOff).toFixed(1) + ' 164 L ' + (-4 + lOff).toFixed(1) + ' 164 L -2 88 Z" fill="' + botCol + '" />' +
        '<path d="M 2 88 L ' + (6 + rOff).toFixed(1) + ' 164 L ' + (20 + rOff).toFixed(1) + ' 164 L 16 88 Z" fill="' + botCol + '" />' +
        '<ellipse cx="' + (-10 + lOff).toFixed(1) + '" cy="167" rx="12" ry="6" fill="#2A2433" />' +
        '<ellipse cx="' + (14 + rOff).toFixed(1) + '" cy="167" rx="12" ry="6" fill="#2A2433" />';
    }

    // Arms adjusted by pose
    var armPath = "";
    if (pose === "holding_hands") {
      armPath =
        '<path d="M 16 26 Q 38 48 52 56" stroke="' + topCol + '" stroke-width="14" stroke-linecap="round" fill="none" />' +
        '<circle cx="54" cy="57" r="7" fill="' + skin + '" />' +
        '<path d="M -20 26 Q -34 52 -24 72" stroke="' + topCol + '" stroke-width="13" stroke-linecap="round" fill="none" />';
    } else if (pose === "umbrella_shared") {
      armPath =
        '<path d="M 14 24 Q 30 6 38 -16" stroke="' + topCol + '" stroke-width="13" stroke-linecap="round" fill="none" />' +
        '<circle cx="39" cy="-18" r="7" fill="' + skin + '" />' +
        '<path d="M -18 26 Q -28 54 -18 72" stroke="' + topCol + '" stroke-width="13" stroke-linecap="round" fill="none" />';
    } else if (pose === "solo_window") {
      armPath =
        '<path d="M 16 28 Q 34 44 26 62" stroke="' + topCol + '" stroke-width="13" stroke-linecap="round" fill="none" />' +
        '<path d="M -18 28 Q -32 48 -20 66" stroke="' + topCol + '" stroke-width="13" stroke-linecap="round" fill="none" />';
    } else {
      var armSwing = walkPhase * 10;
      armPath =
        '<path d="M 18 26 Q ' + (30 + armSwing).toFixed(1) + ' 54 ' + (22 + armSwing).toFixed(1) + ' 74" stroke="' + topCol + '" stroke-width="13" stroke-linecap="round" fill="none" />' +
        '<path d="M -18 26 Q ' + (-30 - armSwing).toFixed(1) + ' 54 ' + (-22 - armSwing).toFixed(1) + ' 74" stroke="' + topCol + '" stroke-width="13" stroke-linecap="round" fill="none" />';
    }

    // Back hair / ponytail
    var backHair = "";
    if (hairStyle === "ponytail_flow") {
      backHair =
        '<path d="M -26 -38 Q ' + (-64 + scarfWave1 * 0.4).toFixed(1) + ' -24 ' + (-58 + scarfWave2 * 0.4).toFixed(1) + ' 16 Q -38 2 -24 -20 Z" fill="' + hairCol + '" />';
    } else if (hairStyle === "long_wave") {
      backHair =
        '<path d="M -38 -36 Q -48 8 -34 44 L 32 44 Q 44 8 36 -36 Z" fill="' + hairCol + '" />';
    } else if (hairStyle === "bob_warm") {
      backHair =
        '<path d="M -40 -36 Q -46 -2 -34 14 L 34 14 Q 46 -2 38 -36 Z" fill="' + hairCol + '" />';
    }

    // Front bangs
    var frontHair =
      '<path d="M -40 -38 C -42 -78, 42 -78, 40 -38 C 28 -48, 12 -52, 0 -44 C -14 -52, -28 -48, -40 -38 Z" fill="' + hairCol + '" />';
    if (hairStyle === "parted_soft") {
      frontHair =
        '<path d="M -41 -36 C -42 -80, 42 -80, 41 -36 C 24 -54, 4 -50, -4 -38 C -16 -52, -30 -50, -41 -36 Z" fill="' + hairCol + '" />';
    } else if (hairStyle === "messy_cute") {
      frontHair =
        '<path d="M -41 -36 C -44 -78, 44 -78, 41 -36 C 30 -50, 18 -40, 8 -50 C -2 -40, -16 -52, -41 -36 Z" fill="' + hairCol + '" />';
    }

    // Eyes (blinking vs soft warm dots)
    var eyeSvg = blink
      ? '<path d="M -16 -24 Q -11 -20 -6 -24" stroke="#2B211E" stroke-width="3.2" stroke-linecap="round" fill="none" />' +
        '<path d="M 8 -24 Q 13 -20 18 -24" stroke="#2B211E" stroke-width="3.2" stroke-linecap="round" fill="none" />'
      : '<circle cx="-11" cy="-24" r="3.6" fill="#2B211E" />' +
        '<circle cx="13" cy="-24" r="3.6" fill="#2B211E" />' +
        '<circle cx="-12.2" cy="-25.2" r="1.2" fill="#FFFFFF" />' +
        '<circle cx="11.8" cy="-25.2" r="1.2" fill="#FFFFFF" />';

    // Flowing scarf ribbon
    var scarfTail =
      '<path d="M -12 8 Q ' + (-44 + scarfWave1 * 0.5).toFixed(1) + ' ' + (22 + scarfWave1 * 0.3).toFixed(1) +
      ' ' + (-72 + scarfWave2 * 0.6).toFixed(1) + ' ' + (14 + scarfWave1 * 0.7).toFixed(1) +
      ' Q ' + (-48 + scarfWave1 * 0.3).toFixed(1) + ' ' + (34 + scarfWave2 * 0.3).toFixed(1) +
      ' -8 18 Z" fill="' + scarfCol + '" opacity="0.95" />' +
      '<rect x="-24" y="2" width="48" height="15" rx="7.5" fill="' + scarfCol + '" />';

    // Torso (cozy sweater / dress silhouette)
    var torsoSvg = role === "B"
      ? '<path d="M -24 14 Q -32 58 -36 94 L 36 94 Q 32 58 24 14 Z" fill="' + topCol + '" />'
      : '<rect x="-26" y="14" width="52" height="78" rx="22" fill="' + topCol + '" />';

    return (
      '<g transform="translate(' + x.toFixed(1) + ',' + (y + breatheY).toFixed(1) + ') scale(' + (scale * facing).toFixed(3) + ',' + scale.toFixed(3) + ')">' +
      legsSvg +
      torsoSvg +
      armPath +
      scarfTail +
      '<g transform="rotate(' + headTilt.toFixed(2) + ', 0, -16)">' +
      backHair +
      '<circle cx="0" cy="-28" r="38" fill="' + skin + '" />' +
      '<ellipse cx="-21" cy="-16" rx="7.5" ry="4.2" fill="' + blush + '" opacity="0.58" />' +
      '<ellipse cx="22" cy="-16" rx="7.5" ry="4.2" fill="' + blush + '" opacity="0.58" />' +
      eyeSvg +
      '<path d="M -3 -12 Q 1 -8 5 -12" stroke="#8C584C" stroke-width="2.4" stroke-linecap="round" fill="none" />' +
      frontHair +
      "</g>" +
      "</g>"
    );
  }

  function renderAnimalSvg(kind, x, y, t, scale) {
    var s = scale == null ? 1.0 : scale;
    var bob = Math.sin(t * 2.8) * 3.0;
    if (kind === "cat") {
      var tailWag = Math.sin(t * 3.6) * 14;
      return (
        '<g transform="translate(' + x.toFixed(1) + ',' + y.toFixed(1) + ') scale(' + s.toFixed(2) + ')">' +
        '<path d="M 22 10 Q ' + (46 + tailWag * 0.5).toFixed(1) + ' -8 ' + (38 + tailWag).toFixed(1) + ' -28" stroke="#F8FAFC" stroke-width="7" stroke-linecap="round" fill="none" />' +
        '<ellipse cx="0" cy="4" rx="26" ry="20" fill="#F8FAFC" />' +
        '<circle cx="-10" cy="-18" r="16" fill="#F8FAFC" />' +
        '<polygon points="-24,-26 -18,-42 -8,-30" fill="#F8FAFC" />' +
        '<polygon points="-6,-30 2,-42 6,-24" fill="#F8FAFC" />' +
        '<circle cx="-15" cy="-19" r="2.2" fill="#1E293B" />' +
        '<circle cx="-5" cy="-19" r="2.2" fill="#1E293B" />' +
        '<ellipse cx="-18" cy="-15" rx="3.2" ry="1.8" fill="#FCA5A5" opacity="0.7" />' +
        '<ellipse cx="-2" cy="-15" rx="3.2" ry="1.8" fill="#FCA5A5" opacity="0.7" />' +
        "</g>"
      );
    }
    if (kind === "penguin") {
      var waddle = Math.sin(t * 3.2) * 4.5;
      return (
        '<g transform="translate(' + x.toFixed(1) + ',' + y.toFixed(1) + ') rotate(' + waddle.toFixed(1) + ') scale(' + s.toFixed(2) + ')">' +
        '<ellipse cx="0" cy="-6" rx="22" ry="30" fill="#334155" />' +
        '<ellipse cx="0" cy="-1" rx="14" ry="22" fill="#F8FAFC" />' +
        '<circle cx="-7" cy="-16" r="2.4" fill="#0F172A" />' +
        '<circle cx="7" cy="-16" r="2.4" fill="#0F172A" />' +
        '<polygon points="-4,-11 4,-11 0,-5" fill="#FB923C" />' +
        '<ellipse cx="-11" cy="-12" rx="3.5" ry="2" fill="#FCA5A5" opacity="0.65" />' +
        '<ellipse cx="11" cy="-12" rx="3.5" ry="2" fill="#FCA5A5" opacity="0.65" />' +
        '<ellipse cx="-9" cy="24" rx="7" ry="3.5" fill="#FB923C" />' +
        '<ellipse cx="9" cy="24" rx="7" ry="3.5" fill="#FB923C" />' +
        "</g>"
      );
    }
    if (kind === "fish") {
      var swimX = Math.sin(t * 1.4) * 24;
      var swimY = Math.cos(t * 2.1) * 8;
      return (
        '<g transform="translate(' + (x + swimX).toFixed(1) + ',' + (y + swimY).toFixed(1) + ') scale(' + s.toFixed(2) + ')">' +
        '<ellipse cx="0" cy="0" rx="24" ry="12" fill="#FDBA74" opacity="0.92" />' +
        '<polygon points="-22,0 -38,-12 -38,12" fill="#FB923C" opacity="0.88" />' +
        '<circle cx="11" cy="-3" r="2.4" fill="#1E293B" />' +
        '<circle cx="28" cy="-12" r="3" fill="#FFFFFF" opacity="0.45" />' +
        '<circle cx="35" cy="-22" r="4.5" fill="#FFFFFF" opacity="0.32" />' +
        "</g>"
      );
    }
    // bird (default)
    var flap = Math.sin(t * 6.4) * 10;
    return (
      '<g transform="translate(' + (x + Math.sin(t * 0.9) * 26).toFixed(1) + ',' + (y + bob).toFixed(1) + ') scale(' + s.toFixed(2) + ')">' +
      '<path d="M -22 ' + (-flap).toFixed(1) + ' Q -10 -12 0 0 Q 10 -12 22 ' + (-flap).toFixed(1) + '" stroke="#FFFBEB" stroke-width="4.5" stroke-linecap="round" fill="none" />' +
      '<path d="M 18 ' + (14 - flap * 0.6).toFixed(1) + ' Q 28 4 36 14 Q 44 4 54 ' + (14 - flap * 0.6).toFixed(1) + '" stroke="#FFFBEB" stroke-width="3.6" stroke-linecap="round" fill="none" opacity="0.82" />' +
      "</g>"
    );
  }

  function renderCoupleForPose(pose, t, variation, anchorX, anchorY, scale) {
    var ax = anchorX == null ? 540 : anchorX;
    var ay = anchorY == null ? 1020 : anchorY;
    var s = scale == null ? 1.15 : scale;

    if (pose === "solo_window") {
      return renderPersonSvg({
        x: ax,
        y: ay,
        scale: s,
        facing: 1,
        role: "B",
        t: t,
        pose: "solo_window",
        variation: variation,
      });
    }

    if (pose === "umbrella_shared") {
      var umbSway = Math.sin(t * 1.8) * 3.0;
      var umbSvg =
        '<g transform="translate(' + ax.toFixed(1) + ',' + (ay - 125 * s).toFixed(1) + ') rotate(' + umbSway.toFixed(2) + ') scale(' + s.toFixed(2) + ')">' +
        '<line x1="0" y1="0" x2="0" y2="128" stroke="#E2E8F0" stroke-width="5" stroke-linecap="round" />' +
        '<path d="M -135 10 C -110 -86, 110 -86, 135 10 Q 90 -8 45 8 Q 0 -8 -45 8 Q -90 -8 -135 10 Z" fill="#F8FAFC" fill-opacity="0.34" stroke="#F1F5F9" stroke-width="4" />' +
        '<path d="M -45 8 Q -22 -74 0 -76 Q 22 -74 45 8" fill="none" stroke="rgba(255,255,255,0.45)" stroke-width="2.5" />' +
        "</g>";
      return (
        renderPersonSvg({ x: ax - 54 * s, y: ay, scale: s, facing: 1, role: "A", t: t, pose: "umbrella_shared", variation: variation }) +
        renderPersonSvg({ x: ax + 54 * s, y: ay + 6 * s, scale: s * 0.96, facing: -1, role: "B", t: t, pose: "holding_hands", variation: variation }) +
        umbSvg
      );
    }

    if (pose === "sitting_bench") {
      return (
        renderPersonSvg({ x: ax - 64 * s, y: ay, scale: s, facing: 1, role: "A", t: t, pose: "sitting_bench", variation: variation }) +
        renderPersonSvg({ x: ax + 64 * s, y: ay + 4 * s, scale: s * 0.96, facing: -1, role: "B", t: t, pose: "sitting_bench", variation: variation })
      );
    }

    if (pose === "looking_up_moon") {
      return (
        renderPersonSvg({ x: ax - 60 * s, y: ay, scale: s, facing: 1, role: "A", t: t, pose: "looking_up_moon", variation: variation }) +
        renderPersonSvg({ x: ax + 60 * s, y: ay + 4 * s, scale: s * 0.96, facing: -1, role: "B", t: t, pose: "looking_up_moon", variation: variation })
      );
    }

    if (pose === "walking") {
      var walkDrift = Math.sin(t * 0.7) * 26;
      return (
        renderPersonSvg({ x: ax - 56 * s + walkDrift, y: ay, scale: s, facing: 1, role: "A", t: t, pose: "walking", variation: variation }) +
        renderPersonSvg({ x: ax + 56 * s + walkDrift, y: ay + 4 * s, scale: s * 0.96, facing: 1, role: "B", t: t, pose: "walking", variation: variation })
      );
    }

    // Default: holding_hands
    return (
      renderPersonSvg({ x: ax - 58 * s, y: ay, scale: s, facing: 1, role: "A", t: t, pose: "holding_hands", variation: variation }) +
      renderPersonSvg({ x: ax + 58 * s, y: ay + 4 * s, scale: s * 0.96, facing: -1, role: "B", t: t, pose: "holding_hands", variation: variation })
    );
  }

  root.ThaiMVCharacters = {
    ANIMALS: ANIMALS,
    deriveVariation: deriveVariation,
    renderPersonSvg: renderPersonSvg,
    renderAnimalSvg: renderAnimalSvg,
    renderCoupleForPose: renderCoupleForPose,
  };
})(typeof globalThis !== "undefined" ? globalThis : this);
