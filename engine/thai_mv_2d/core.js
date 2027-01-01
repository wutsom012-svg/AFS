/* Mode 11 — Deterministic 2D Studio Controller (initMV / stepFrame / seekTime / getDebugState) */
(function (root) {
  "use strict";

  var _plan = null;
  var _variation = null;
  var _t = 0;
  var _frame = 0;
  var _fps = 30;
  var _duration = 45;
  var _activeScene = null;
  var _activeSceneIdx = 0;
  var _activeLyric = null;
  var _activeWord = "";
  var _lastCueKey = "";
  var _wmReadyPromise = Promise.resolve(false);

  function clamp(v, lo, hi) {
    return v < lo ? lo : v > hi ? hi : v;
  }

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function computeCameraTransform(motion, progress) {
    var p = clamp(progress, 0, 1);
    var scale = 1.0;
    var tx = 0;
    var ty = 0;
    if (motion === "slow_push_in") {
      scale = 1.0 + 0.055 * p;
      ty = -14 * p;
    } else if (motion === "soft_zoom_out") {
      scale = 1.055 - 0.055 * p;
      ty = -10 * (1 - p);
    } else if (motion === "gentle_pan_left") {
      scale = 1.045;
      tx = 22 - 44 * p;
    } else if (motion === "gentle_pan_right") {
      scale = 1.045;
      tx = -22 + 44 * p;
    } else if (motion === "drift_up") {
      scale = 1.035;
      ty = 18 - 36 * p;
    } else {
      scale = 1.015 + 0.012 * Math.sin(p * Math.PI * 2);
    }
    var cx = 540;
    var cy = 960;
    return (
      "translate(" + (cx + tx).toFixed(2) + "," + (cy + ty).toFixed(2) + ") " +
      "scale(" + scale.toFixed(4) + ") " +
      "translate(" + (-cx) + "," + (-cy) + ")"
    );
  }

  function findSceneAt(t) {
    var sb = (_plan && _plan.storyboard) || [];
    if (!sb.length) {
      return {
        idx: 0,
        scene: {
          start: 0,
          end: _duration,
          scene_type: "twilight_bench",
          mood: (_plan && _plan.detected_mood) || "romantic",
          couple_pose: "holding_hands",
          camera_motion: "slow_push_in",
        },
      };
    }
    for (var i = 0; i < sb.length; i++) {
      var sc = sb[i];
      if (t >= Number(sc.start || 0) && (t < Number(sc.end || _duration) || i === sb.length - 1)) {
        return { idx: i, scene: sc };
      }
    }
    return { idx: sb.length - 1, scene: sb[sb.length - 1] };
  }

  function findLyricAt(t) {
    var list = (_plan && _plan.lyrics) || [];
    for (var i = 0; i < list.length; i++) {
      var cue = list[i];
      if (t >= Number(cue.start || 0) && t <= Number(cue.end || 0)) {
        return { idx: i, cue: cue };
      }
    }
    return null;
  }

  function renderWatermark(wm) {
    var el = document.getElementById("mv-watermark");
    if (!el) return;
    el.innerHTML = "";
    _wmReadyPromise = Promise.resolve(false);
    if (!wm) {
      el.style.display = "none";
      return;
    }
    var opacity = clamp(Number(wm.opacity != null ? wm.opacity : 0.72), 0.05, 0.90);
    el.style.opacity = String(opacity);
    el.style.left = "44px";
    el.style.top = "215px";
    el.style.display = "flex";

    var uri = wm.logo_data_uri || wm.logoDataUri || "";
    if (uri) {
      var img = document.createElement("img");
      img.alt = wm.handle || "@wureqphysics";
      img.style.width = Math.max(48, Number(wm.scale_width || 240)) + "px";
      _wmReadyPromise = new Promise(function (resolve) {
        img.onload = function () { resolve(true); };
        img.onerror = function () { resolve(false); };
        img.src = uri;
      });
      el.appendChild(img);
      return;
    }
    var handle = String(wm.handle || "").trim();
    if (handle) {
      var span = document.createElement("span");
      span.className = "wm-handle";
      span.textContent = handle;
      el.appendChild(span);
    } else {
      el.style.display = "none";
    }
  }

  function updateLyricsDom(t) {
    var box = document.getElementById("mv-lyrics-box");
    var content = document.getElementById("mv-lyrics-content");
    if (!box || !content) return;

    var found = findLyricAt(t);
    if (!found) {
      _activeLyric = null;
      _activeWord = "";
      if (_lastCueKey !== "__empty__") {
        content.innerHTML = "";
        _lastCueKey = "__empty__";
      }
      box.style.opacity = "0";
      return;
    }

    var cue = found.cue;
    _activeLyric = cue;
    var cueKey = found.idx + ":" + cue.text;
    var lines = String(cue.text || "").split("\n");
    var words = Array.isArray(cue.words) && cue.words.length ? cue.words : [{ text: cue.text, start: cue.start, end: cue.end }];

    // Smooth fade-in/out over 0.16s at cue edges
    var fadeIn = clamp((t - cue.start) / 0.16, 0, 1);
    var fadeOut = clamp((cue.end - t) / 0.16, 0, 1);
    box.style.opacity = Math.min(fadeIn, fadeOut).toFixed(3);

    // Map words back onto lines preserving exact 1-2 line layout
    var activeWordText = "";
    var wordPtr = 0;
    var htmlLines = [];
    for (var li = 0; li < lines.length; li++) {
      var lineRaw = lines[li].trim();
      var lineTargetNoSpace = lineRaw.replace(/\s+/g, "");
      var accNoSpace = "";
      var spans = [];

      while (wordPtr < words.length) {
        var wObj = words[wordPtr];
        var wTxt = String(wObj.text || "");
        var cls = "lyric-word";
        if (t >= Number(wObj.start || 0) && t <= Number(wObj.end || 0)) {
          cls += " active";
          activeWordText = wTxt;
        } else if (t > Number(wObj.end || 0)) {
          cls += " spoken";
        }
        spans.push('<span class="' + cls + '">' + escapeHtml(wTxt) + "</span>");
        accNoSpace += wTxt.replace(/\s+/g, "");
        wordPtr++;
        if (li < lines.length - 1 && accNoSpace.length >= lineTargetNoSpace.length) {
          break;
        }
      }
      if (spans.length) {
        htmlLines.push('<div class="lyric-line">' + spans.join("") + "</div>");
      }
    }

    if (!activeWordText && words.length) {
      activeWordText = String(words[words.length - 1].text || "");
    }
    _activeWord = activeWordText;
    content.innerHTML = htmlLines.join("");
    _lastCueKey = cueKey;
  }

  function renderFrameAt(t) {
    var svg = document.getElementById("mv-svg");
    if (!svg || !_plan) return;

    var found = findSceneAt(t);
    var sc = found.scene;
    _activeScene = sc;
    _activeSceneIdx = found.idx;

    var scStart = Number(sc.start || 0);
    var scEnd = Math.max(scStart + 0.1, Number(sc.end || _duration));
    var scProg = clamp((t - scStart) / (scEnd - scStart), 0, 1);

    // Subtle smooth fade-in at scene boundary for gentle storybook crossfade feel
    var sceneOpacity = 1.0;
    if (found.idx > 0 && (t - scStart) < 0.35) {
      sceneOpacity = clamp(0.45 + 0.55 * ((t - scStart) / 0.35), 0.45, 1.0);
    }

    var camTf = computeCameraTransform(sc.camera_motion || "slow_push_in", scProg);
    var inner = root.ThaiMVScenes.renderSceneSvg(
      sc.scene_type || "twilight_bench",
      sc.mood || _plan.detected_mood || "romantic",
      sc.couple_pose || "holding_hands",
      t,
      _plan.seed || 1337,
      _variation
    );

    svg.innerHTML = '<g id="mv-camera" transform="' + camTf + '" opacity="' + sceneOpacity.toFixed(3) + '">' + inner + "</g>";

    updateLyricsDom(t);

    var fill = document.getElementById("mv-progress-fill");
    if (fill) {
      var pct = clamp((t / Math.max(0.1, _duration)) * 100, 0, 100);
      fill.style.width = pct.toFixed(2) + "%";
    }
  }

  root.initMV = function (plan) {
    _plan = plan || {};
    _fps = Math.max(15, Number(_plan.fps || 30));
    _duration = Math.max(1.0, Number(_plan.duration_sec || _plan.duration || 45.0));
    _t = 0;
    _frame = 0;
    _lastCueKey = "";
    _variation = root.ThaiMVCharacters.deriveVariation(_plan.seed || 1337);

    var badge = document.getElementById("mv-song-badge");
    if (badge) {
      var titleStr = String(_plan.song_title || "").trim();
      var artistStr = String(_plan.artist || "").trim();
      var label = titleStr && artistStr ? ("\u266A " + titleStr + " \u2014 " + artistStr) : (titleStr ? ("\u266A " + titleStr) : "");
      badge.textContent = label;
      badge.style.display = label ? "block" : "none";
    }

    renderWatermark(_plan.watermark || null);
    renderFrameAt(0);
    return {
      ok: true,
      duration_sec: _duration,
      fps: _fps,
      scenes: (_plan.storyboard || []).length,
      lyrics: (_plan.lyrics || []).length,
      seed: _plan.seed || 1337,
      mood: _plan.detected_mood || "romantic",
    };
  };

  root.waitWatermarkReady = function () {
    return _wmReadyPromise;
  };

  root.stepFrame = function (dt) {
    if (!_plan) {
      throw new Error("MV not initialized; call window.initMV(plan) first");
    }
    var step = Number(dt || (1 / _fps));
    renderFrameAt(_t);
    var res = {
      frame: _frame,
      t: Number(_t.toFixed(4)),
      done: _t >= _duration,
      sceneType: _activeScene ? _activeScene.scene_type : "",
      mood: _activeScene ? _activeScene.mood : "",
    };
    _t += step;
    _frame += 1;
    return res;
  };

  root.seekTime = function (tSec) {
    if (!_plan) {
      throw new Error("MV not initialized; call window.initMV(plan) first");
    }
    _t = clamp(Number(tSec || 0), 0, _duration);
    renderFrameAt(_t);
    return root.getDebugState();
  };

  root.getDebugState = function () {
    var box = document.getElementById("mv-lyrics-box");
    var wmEl = document.getElementById("mv-watermark");
    var activeWordEl = document.querySelector(".lyric-word.active");
    var wmRect = wmEl ? wmEl.getBoundingClientRect() : { left: 42, top: 130, width: 0, height: 0 };
    var boxRect = box ? box.getBoundingClientRect() : { top: 1320, bottom: 1520 };
    var activeColor = activeWordEl ? root.getComputedStyle(activeWordEl).color : "";
    return {
      t: Number(_t.toFixed(4)),
      frame: _frame,
      duration_sec: _duration,
      sceneIndex: _activeSceneIdx,
      sceneType: _activeScene ? _activeScene.scene_type : "",
      mood: _activeScene ? _activeScene.mood : (_plan ? _plan.detected_mood : ""),
      couplePose: _activeScene ? _activeScene.couple_pose : "",
      cameraMotion: _activeScene ? _activeScene.camera_motion : "",
      activeLyric: _activeLyric ? _activeLyric.text : "",
      activeWord: _activeWord,
      activeWordColor: activeColor,
      lyricBoxTop: Math.round(boxRect.top),
      lyricBoxBottom: Math.round(boxRect.bottom),
      watermark: {
        left: Math.round(wmRect.left),
        top: Math.round(wmRect.top),
        opacity: wmEl ? Number(wmEl.style.opacity || 0.22) : 0.22,
        hasImg: Boolean(wmEl && wmEl.querySelector("img")),
        text: wmEl ? wmEl.textContent.trim() : "",
      },
      seed: _plan ? _plan.seed : 0,
      variation: _variation,
      allSceneTypesSupported: root.ThaiMVScenes.SCENE_TYPES.slice(),
      allMoodsSupported: Object.keys(root.ThaiMVScenes.MOOD_PALETTES),
    };
  };
})(typeof globalThis !== "undefined" ? globalThis : this);
