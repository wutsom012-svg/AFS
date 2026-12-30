/* Mode 11 — 8 Curated 2D Storybook Scene Templates + 4 Dynamic Mood Palettes */
(function (root) {
  "use strict";

  var MOOD_PALETTES = {
    romantic: {
      skyTop: "#2B193D",
      skyMid: "#8D4B63",
      skyLow: "#F4A28C",
      skyGlow: "#FDE2B8",
      groundFar: "#432544",
      groundNear: "#25142C",
      accent: "#FDA4AF",
      moon: "#FFF7D6",
      particle: "#FDE68A",
    },
    heartbreak: {
      skyTop: "#0F172A",
      skyMid: "#1E294B",
      skyLow: "#424874",
      skyGlow: "#7B8AB8",
      groundFar: "#1D243C",
      groundNear: "#111626",
      accent: "#93C5FD",
      moon: "#E2E8F0",
      particle: "#BFDBFE",
    },
    nostalgic: {
      skyTop: "#241914",
      skyMid: "#6B4226",
      skyLow: "#C9844E",
      skyGlow: "#F6D399",
      groundFar: "#3D2619",
      groundNear: "#22140D",
      accent: "#FCD34D",
      moon: "#FEF3C7",
      particle: "#FDE68A",
    },
    hopeful: {
      skyTop: "#1E3054",
      skyMid: "#5378A6",
      skyLow: "#B5D3EE",
      skyGlow: "#FDE4CF",
      groundFar: "#34506E",
      groundNear: "#1E3147",
      accent: "#FDE047",
      moon: "#FFFBEB",
      particle: "#FFFFFF",
    },
  };

  var SCENE_TYPES = [
    "twilight_bench",
    "red_thread_moon",
    "rainy_umbrella",
    "sunset_crosswalk",
    "lotus_stupa_calm",
    "reincarnation_wheel",
    "starry_window",
    "sunrise_horizon",
  ];

  function getPalette(mood) {
    return MOOD_PALETTES[mood] || MOOD_PALETTES.romantic;
  }

  function renderStars(count, seed, t, color) {
    var out = "";
    var n = Math.max(12, Math.min(48, count || 28));
    for (var i = 0; i < n; i++) {
      var h1 = ((i * 7919 + seed * 31) % 1000) / 1000;
      var h2 = ((i * 6271 + seed * 17) % 1000) / 1000;
      var sx = 40 + h1 * 1000;
      var sy = 60 + h2 * 760;
      var r = 1.4 + ((i * 13) % 4) * 0.9;
      var tw = 0.35 + 0.65 * (0.5 + 0.5 * Math.sin(t * (1.4 + (i % 5) * 0.4) + i));
      out += '<circle cx="' + sx.toFixed(1) + '" cy="' + sy.toFixed(1) + '" r="' + r.toFixed(1) + '" fill="' + (color || "#FFFFFF") + '" opacity="' + tw.toFixed(2) + '" />';
    }
    return out;
  }

  function renderClouds(t, offset, fill, opacity) {
    var drift = (t * 10 + (offset || 0)) % 1400;
    var x1 = -160 + drift;
    var x2 = -160 + ((drift + 680) % 1400);
    var op = opacity == null ? 0.22 : opacity;
    return (
      '<g opacity="' + op.toFixed(2) + '" fill="' + fill + '">' +
      '<ellipse cx="' + x1.toFixed(1) + '" cy="360" rx="180" ry="38" />' +
      '<ellipse cx="' + (x1 + 70).toFixed(1) + '" cy="342" rx="115" ry="32" />' +
      '<ellipse cx="' + x2.toFixed(1) + '" cy="490" rx="210" ry="42" />' +
      '<ellipse cx="' + (x2 - 80).toFixed(1) + '" cy="472" rx="125" ry="34" />' +
      "</g>"
    );
  }

  function renderFireflies(t, seed, color, count) {
    var out = "";
    var n = count || 18;
    for (var i = 0; i < n; i++) {
      var bx = 90 + (((i * 3571 + seed * 19) % 900));
      var by = 620 + (((i * 2237 + seed * 29) % 620));
      var dx = Math.sin(t * (0.9 + (i % 4) * 0.25) + i) * 32;
      var dy = Math.cos(t * (0.8 + (i % 3) * 0.3) + i * 1.7) * 26 - (t * 6 % 40);
      var glow = 0.25 + 0.65 * (0.5 + 0.5 * Math.sin(t * 2.8 + i * 2.1));
      var r = 2.4 + (i % 3) * 1.4;
      out += '<circle cx="' + (bx + dx).toFixed(1) + '" cy="' + (by + dy).toFixed(1) + '" r="' + r.toFixed(1) + '" fill="' + color + '" opacity="' + glow.toFixed(2) + '" />';
    }
    return out;
  }

  function renderRain(t, seed) {
    var out = '<g stroke="#BFDBFE" stroke-linecap="round">';
    for (var i = 0; i < 42; i++) {
      var rx = ((i * 293 + seed * 13) % 1160) - 40;
      var speed = 520 + (i % 5) * 90;
      var ry = ((i * 173 + t * speed) % 1860) - 100;
      var len = 34 + (i % 3) * 14;
      var op = 0.18 + (i % 4) * 0.08;
      out += '<line x1="' + rx.toFixed(1) + '" y1="' + ry.toFixed(1) + '" x2="' + (rx - 12).toFixed(1) + '" y2="' + (ry + len).toFixed(1) + '" stroke-width="2.2" opacity="' + op.toFixed(2) + '" />';
    }
    out += "</g>";
    return out;
  }

  function renderSceneSvg(sceneType, mood, couplePose, t, seed, variation) {
    var pal = getPalette(mood);
    var Chars = root.ThaiMVCharacters;
    var gradId = "sky_" + sceneType;
    var sunGlowId = "glow_" + sceneType;

    var defs =
      "<defs>" +
      '<linearGradient id="' + gradId + '" x1="0" y1="0" x2="0" y2="1">' +
      '<stop offset="0%" stop-color="' + pal.skyTop + '" />' +
      '<stop offset="46%" stop-color="' + pal.skyMid + '" />' +
      '<stop offset="82%" stop-color="' + pal.skyLow + '" />' +
      '<stop offset="100%" stop-color="' + pal.groundFar + '" />' +
      "</linearGradient>" +
      '<radialGradient id="' + sunGlowId + '" cx="50%" cy="50%" r="50%">' +
      '<stop offset="0%" stop-color="' + pal.skyGlow + '" stop-opacity="0.72" />' +
      '<stop offset="55%" stop-color="' + pal.skyLow + '" stop-opacity="0.22" />' +
      '<stop offset="100%" stop-color="' + pal.skyMid + '" stop-opacity="0" />' +
      "</radialGradient>" +
      "</defs>";

    var bg = '<rect x="-80" y="-80" width="1240" height="2080" fill="url(#' + gradId + ')" />';
    var stars = renderStars(variation.starDensity, seed, t, pal.particle);
    var clouds = renderClouds(t, variation.cloudOffset, pal.skyGlow, 0.22);
    var mid = "";
    var chars = "";
    var fg = "";

    if (sceneType === "twilight_bench") {
      mid =
        '<circle cx="540" cy="640" r="320" fill="url(#' + sunGlowId + ')" />' +
        '<circle cx="540" cy="640" r="98" fill="' + pal.moon + '" opacity="0.92" />' +
        '<path d="M -60 1160 Q 260 1020 540 1110 Q 840 1200 1140 1080 L 1140 1980 L -60 1980 Z" fill="' + pal.groundFar + '" />' +
        '<path d="M -60 1230 Q 420 1170 1140 1245 L 1140 1980 L -60 1980 Z" fill="' + pal.groundNear + '" />' +
        // Vintage streetlamp
        '<line x1="860" y1="620" x2="860" y2="1240" stroke="#1E1B2E" stroke-width="10" />' +
        '<path d="M 860 630 Q 820 590 790 620" stroke="#1E1B2E" stroke-width="8" fill="none" />' +
        '<circle cx="790" cy="640" r="110" fill="url(#' + sunGlowId + ')" opacity="0.65" />' +
        '<circle cx="790" cy="638" r="16" fill="#FEF08A" />' +
        // Park bench back
        '<rect x="310" y="1060" width="460" height="22" rx="8" fill="#5C3D2E" />' +
        '<rect x="310" y="1100" width="460" height="22" rx="8" fill="#5C3D2E" />' +
        '<rect x="335" y="1050" width="16" height="175" rx="6" fill="#3B251B" />' +
        '<rect x="729" y="1050" width="16" height="175" rx="6" fill="#3B251B" />';
      chars = Chars.renderCoupleForPose(couplePose || "sitting_bench", t, variation, 540, 1020, 1.16);
      fg =
        '<rect x="295" y="1152" width="490" height="24" rx="10" fill="#7C533D" />' +
        Chars.renderAnimalSvg(variation.animal, 240, 1210, t, 1.05) +
        renderFireflies(t, seed, pal.particle, 16);
    } else if (sceneType === "red_thread_moon") {
      var threadWave = Math.sin(t * 2.5) * 26;
      mid =
        '<circle cx="540" cy="520" r="390" fill="url(#' + sunGlowId + ')" />' +
        '<circle cx="540" cy="520" r="195" fill="' + pal.moon + '" opacity="0.95" />' +
        '<circle cx="595" cy="485" r="165" fill="' + pal.skyMid + '" opacity="0.16" />' +
        '<path d="M -60 1200 Q 540 1120 1140 1200 L 1140 1980 L -60 1980 Z" fill="' + pal.groundNear + '" />';
      chars = Chars.renderCoupleForPose(couplePose || "looking_up_moon", t, variation, 540, 1045, 1.18);
      fg =
        // Glowing red thread of fate looping gracefully between the couple
        '<path d="M 410 1110 C 460 ' + (1055 + threadWave).toFixed(1) + ', 620 ' + (1165 - threadWave).toFixed(1) + ', 670 1110" stroke="#FB7185" stroke-width="6" stroke-linecap="round" fill="none" opacity="0.92" />' +
        '<path d="M 410 1110 C 460 ' + (1055 + threadWave).toFixed(1) + ', 620 ' + (1165 - threadWave).toFixed(1) + ', 670 1110" stroke="#FECDD3" stroke-width="2.2" stroke-linecap="round" fill="none" />' +
        Chars.renderAnimalSvg("bird", 270, 390, t, 1.1) +
        renderFireflies(t, seed, "#FDA4AF", 20);
    } else if (sceneType === "rainy_umbrella") {
      mid =
        // Distant soft bokeh city lights
        '<circle cx="190" cy="860" r="46" fill="#FDE68A" opacity="0.24" />' +
        '<circle cx="340" cy="790" r="32" fill="#93C5FD" opacity="0.25" />' +
        '<circle cx="770" cy="820" r="54" fill="#FDA4AF" opacity="0.22" />' +
        '<circle cx="910" cy="890" r="36" fill="#FDE68A" opacity="0.24" />' +
        // City skyline silhouettes
        '<rect x="40" y="760" width="160" height="460" rx="8" fill="' + pal.groundFar + '" opacity="0.65" />' +
        '<rect x="240" y="840" width="190" height="380" rx="8" fill="' + pal.groundFar + '" opacity="0.58" />' +
        '<rect x="690" y="790" width="180" height="430" rx="8" fill="' + pal.groundFar + '" opacity="0.62" />' +
        '<rect x="890" y="870" width="170" height="350" rx="8" fill="' + pal.groundFar + '" opacity="0.55" />' +
        // Wet street & glowing puddle reflections
        '<rect x="-60" y="1180" width="1200" height="800" fill="' + pal.groundNear + '" />' +
        '<ellipse cx="540" cy="1275" rx="280" ry="30" fill="' + pal.accent + '" opacity="0.18" />' +
        '<ellipse cx="540" cy="1275" rx="160" ry="14" fill="#FFFFFF" opacity="0.14" />';
      chars = Chars.renderCoupleForPose(couplePose || "umbrella_shared", t, variation, 540, 1030, 1.16);
      fg =
        Chars.renderAnimalSvg("cat", 845, 1215, t, 0.95) +
        renderRain(t, seed);
    } else if (sceneType === "sunset_crosswalk") {
      mid =
        '<circle cx="540" cy="790" r="340" fill="url(#' + sunGlowId + ')" />' +
        '<circle cx="540" cy="790" r="126" fill="' + pal.moon + '" opacity="0.90" />' +
        // Utility poles & aesthetic wires
        '<line x1="130" y1="240" x2="130" y2="1200" stroke="#1E182A" stroke-width="12" />' +
        '<line x1="88" y1="320" x2="174" y2="320" stroke="#1E182A" stroke-width="7" />' +
        '<line x1="955" y1="270" x2="955" y2="1200" stroke="#1E182A" stroke-width="11" />' +
        '<path d="M 130 320 Q 540 430 955 340" stroke="#1E182A" stroke-width="3" fill="none" opacity="0.72" />' +
        '<path d="M 130 365 Q 540 490 955 385" stroke="#1E182A" stroke-width="2.5" fill="none" opacity="0.58" />' +
        // Road & crosswalk stripes
        '<rect x="-60" y="1145" width="1200" height="835" fill="' + pal.groundNear + '" />' +
        '<polygon points="220,1205 320,1205 260,1285 140,1285" fill="#F8FAFC" opacity="0.34" />' +
        '<polygon points="400,1205 500,1205 475,1285 365,1285" fill="#F8FAFC" opacity="0.34" />' +
        '<polygon points="580,1205 680,1205 695,1285 585,1285" fill="#F8FAFC" opacity="0.34" />' +
        '<polygon points="760,1205 860,1205 910,1285 790,1285" fill="#F8FAFC" opacity="0.34" />';
      chars = Chars.renderCoupleForPose(couplePose || "walking", t, variation, 540, 1020, 1.15);
      fg =
        Chars.renderAnimalSvg("bird", 680, 460, t, 1.0) +
        renderFireflies(t, seed, pal.particle, 14);
    } else if (sceneType === "lotus_stupa_calm") {
      var ripple = Math.sin(t * 2.2) * 8;
      mid =
        '<circle cx="540" cy="560" r="340" fill="url(#' + sunGlowId + ')" />' +
        '<circle cx="540" cy="560" r="135" fill="' + pal.moon + '" opacity="0.90" />' +
        // Distant serene stupa silhouette
        '<path d="M 480 990 L 600 990 L 580 930 Q 540 855 500 930 Z" fill="' + pal.groundFar + '" opacity="0.78" />' +
        '<polygon points="532,870 548,870 540,775" fill="' + pal.groundFar + '" opacity="0.78" />' +
        '<path d="M -60 1000 Q 540 960 1140 1000 L 1140 1980 L -60 1980 Z" fill="' + pal.groundNear + '" />' +
        // Calm lotus pond shimmer
        '<ellipse cx="540" cy="1230" rx="' + (320 + ripple).toFixed(1) + '" ry="24" fill="' + pal.skyGlow + '" opacity="0.16" />' +
        // Floating lotus blossoms
        '<g transform="translate(220,1220)"><ellipse cx="0" cy="8" rx="46" ry="12" fill="#1E3A3A" /><path d="M -24 4 Q -12 -22 0 4 Q 12 -22 24 4 Z" fill="#FBCFE8" /><path d="M -14 4 Q 0 -28 14 4 Z" fill="#F472B6" /></g>' +
        '<g transform="translate(860,1245)"><ellipse cx="0" cy="8" rx="52" ry="14" fill="#1E3A3A" /><path d="M -26 4 Q -12 -24 0 4 Q 12 -24 26 4 Z" fill="#FBCFE8" /><path d="M -14 4 Q 0 -30 14 4 Z" fill="#F472B6" /></g>';
      chars = Chars.renderCoupleForPose(couplePose || "holding_hands", t, variation, 540, 1020, 1.14);
      fg =
        Chars.renderAnimalSvg("fish", 520, 1255, t, 0.95) +
        renderFireflies(t, seed, "#FDE68A", 22);
    } else if (sceneType === "reincarnation_wheel") {
      var wheelRot = (t * 8.5) % 360;
      var spokes = "";
      for (var k = 0; k < 8; k++) {
        var ang = (k * 45) * Math.PI / 180;
        spokes += '<line x1="0" y1="0" x2="' + (Math.cos(ang) * 235).toFixed(1) + '" y2="' + (Math.sin(ang) * 235).toFixed(1) + '" stroke="' + pal.accent + '" stroke-width="5" opacity="0.52" />';
      }
      mid =
        '<circle cx="540" cy="670" r="370" fill="url(#' + sunGlowId + ')" />' +
        '<g transform="translate(540,670) rotate(' + wheelRot.toFixed(2) + ')">' +
        '<circle cx="0" cy="0" r="240" fill="none" stroke="' + pal.accent + '" stroke-width="8" opacity="0.55" />' +
        '<circle cx="0" cy="0" r="175" fill="none" stroke="' + pal.skyGlow + '" stroke-width="3" stroke-dasharray="14 10" opacity="0.6" />' +
        spokes +
        '<circle cx="0" cy="0" r="36" fill="' + pal.skyGlow + '" opacity="0.82" />' +
        "</g>" +
        '<path d="M -60 1190 Q 540 1120 1140 1190 L 1140 1980 L -60 1980 Z" fill="' + pal.groundNear + '" />';
      chars = Chars.renderCoupleForPose(couplePose || "holding_hands", t, variation, 540, 1045, 1.15);
      fg = renderFireflies(t, seed, pal.particle, 24);
    } else if (sceneType === "starry_window") {
      var curtainSway = Math.sin(t * 1.9) * 18;
      var shootX = 160 + ((t * 110 + seed) % 720);
      var shootY = 220 + ((t * 48 + seed) % 340);
      mid =
        '<circle cx="670" cy="430" r="120" fill="url(#' + sunGlowId + ')" />' +
        '<circle cx="670" cy="430" r="68" fill="' + pal.moon + '" opacity="0.95" />' +
        '<line x1="' + shootX.toFixed(1) + '" y1="' + shootY.toFixed(1) + '" x2="' + (shootX - 85).toFixed(1) + '" y2="' + (shootY - 36).toFixed(1) + '" stroke="#FFFBEB" stroke-width="3.5" stroke-linecap="round" opacity="0.72" />' +
        // Cozy bedroom wall frame surrounding big window
        '<path d="M -80 -80 H 1160 V 2000 H -80 Z M 150 250 V 1170 H 930 V 250 Z" fill="' + pal.groundNear + '" fill-rule="evenodd" />' +
        '<rect x="150" y="250" width="780" height="920" fill="none" stroke="#475569" stroke-width="18" rx="10" />' +
        '<line x1="540" y1="250" x2="540" y2="1170" stroke="#475569" stroke-width="12" />' +
        '<line x1="150" y1="730" x2="930" y2="730" stroke="#475569" stroke-width="12" />' +
        // Soft billowing curtain
        '<path d="M 150 250 Q ' + (275 + curtainSway).toFixed(1) + ' 690 ' + (225 + curtainSway * 1.2).toFixed(1) + ' 1170 L 150 1170 Z" fill="#F8FAFC" opacity="0.24" />' +
        '<rect x="120" y="1165" width="840" height="32" rx="10" fill="#5C4033" />';
      chars = Chars.renderCoupleForPose(couplePose || "solo_window", t, variation, 540, 1020, 1.15);
      fg =
        Chars.renderAnimalSvg("cat", 785, 1146, t, 1.0) +
        renderFireflies(t, seed, pal.particle, 12);
    } else {
      // sunrise_horizon
      var sunRiseY = 860 - Math.min(140, t * 2.5);
      mid =
        '<circle cx="540" cy="' + sunRiseY.toFixed(1) + '" r="410" fill="url(#' + sunGlowId + ')" />' +
        '<circle cx="540" cy="' + sunRiseY.toFixed(1) + '" r="145" fill="' + pal.moon + '" opacity="0.96" />' +
        // Calm sea horizon & shimmer lines
        '<rect x="-60" y="960" width="1200" height="1020" fill="' + pal.groundFar + '" />' +
        '<ellipse cx="540" cy="1030" rx="260" ry="18" fill="' + pal.skyGlow + '" opacity="0.38" />' +
        '<ellipse cx="540" cy="1085" rx="190" ry="12" fill="' + pal.skyGlow + '" opacity="0.28" />' +
        '<ellipse cx="540" cy="1135" rx="125" ry="9" fill="' + pal.skyGlow + '" opacity="0.20" />' +
        // Foreground shore silhouette
        '<path d="M -60 1190 Q 480 1125 1140 1210 L 1140 1980 L -60 1980 Z" fill="' + pal.groundNear + '" />';
      chars = Chars.renderCoupleForPose(couplePose || "holding_hands", t, variation, 540, 1020, 1.16);
      fg =
        Chars.renderAnimalSvg(variation.animal === "fish" ? "penguin" : variation.animal, 235, 1190, t, 1.0) +
        Chars.renderAnimalSvg("bird", 740, 440, t, 1.12) +
        renderFireflies(t, seed, pal.particle, 14);
    }

    return defs + bg + stars + clouds + mid + chars + fg;
  }

  root.ThaiMVScenes = {
    MOOD_PALETTES: MOOD_PALETTES,
    SCENE_TYPES: SCENE_TYPES,
    getPalette: getPalette,
    renderSceneSvg: renderSceneSvg,
  };
})(typeof globalThis !== "undefined" ? globalThis : this);
