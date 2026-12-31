/* ============================================================================
 * V9.2 Step C: Deterministic Word-Synced Karaoke Subtitle Engine
 * - Reads window.__KARAOKE_MAP__ (built by scripts/single_shot_tts.py)
 * - Syncs deterministically with HyperFrames (__HF_TIME__ / GSAP globalTimeline)
 * - Fixed at z-index: 65, bottom: 15% (NEVER shaken by camera shake!)
 * - Automatically hides legacy static subtitle bars when active (no double subs)
 * ============================================================================ */
(function () {
  if (window.__V92_KARAOKE_LOADED__) return;
  window.__V92_KARAOKE_LOADED__ = true;

  var KMAP = window.__KARAOKE_MAP__;
  if (!KMAP || KMAP.enabled === false || !Array.isArray(KMAP.scenes) || !KMAP.scenes.length) {
    return;
  }

  var MODE = String(KMAP.category || "anime").toLowerCase().indexOf("dharma") !== -1 ? "dharma" : "anime";
  var SCENES = KMAP.scenes;

  function ensureStyles() {
    if (document.getElementById("v92-karaoke-style")) return;
    var st = document.createElement("style");
    st.id = "v92-karaoke-style";
    if (MODE === "anime") {
      st.textContent =
        ".sub-clip,.sub-inner,.subtitle-box{display:none!important;visibility:hidden!important;opacity:0!important;}" +
        "#v92-karaoke-wrap{position:fixed;left:56px;right:164px;bottom:22%;transform:none;" +
        "width:auto;max-width:none;z-index:65;pointer-events:none;text-align:center;" +
        "font-family:'Loma','Prompt','Kanit','Sarabun','Noto Sans Thai',sans-serif;}" +
        ".v92-k-pill{display:inline-block;max-width:100%;padding:12px 22px;border-radius:18px;" +
        "background:rgba(10,14,26,0.62);backdrop-filter:blur(4px);" +
        "box-shadow:0 8px 28px rgba(0,0,0,0.45);line-height:1.42;}" +
        ".v92-k-word{display:inline-block;margin:0;white-space:pre-wrap;font-size:38px;font-weight:800;" +
        "color:#f8fafc;opacity:0.82;transition:transform 0.08s ease-out,color 0.08s ease-out;" +
        "text-shadow:-3px -3px 0 #090d16,3px -3px 0 #090d16,-3px 3px 0 #090d16,3px 3px 0 #090d16,0 5px 14px rgba(0,0,0,0.85);}" +
        ".v92-k-word.past{color:#e2e8f0;opacity:0.96;}" +
        ".v92-k-word.active{color:#fde047;opacity:1;transform:scale(1.10) translateY(-2px);" +
        "text-shadow:-3px -3px 0 #090d16,3px -3px 0 #090d16,-3px 3px 0 #090d16,3px 3px 0 #090d16,0 0 22px rgba(250,204,21,0.75);}";
    } else {
      st.textContent =
        ".sub-clip,.sub-inner,.subtitle-box{display:none!important;visibility:hidden!important;opacity:0!important;}" +
        "#v92-karaoke-wrap{position:fixed;left:56px;right:164px;bottom:22%;transform:none;" +
        "width:auto;max-width:none;z-index:65;pointer-events:none;text-align:center;" +
        "font-family:'Loma','Sarabun','Prompt','Noto Sans Thai',sans-serif;}" +
        ".v92-k-pill{display:inline-block;max-width:100%;padding:14px 24px;border-radius:18px;" +
        "background:rgba(20,16,10,0.60);border:1px solid rgba(245,208,138,0.28);" +
        "box-shadow:0 8px 26px rgba(0,0,0,0.38);line-height:1.48;}" +
        ".v92-k-word{display:inline-block;margin:0;white-space:pre-wrap;font-size:36px;font-weight:700;" +
        "color:#f5f0e6;opacity:0.76;transition:color 0.12s ease,opacity 0.12s ease;" +
        "text-shadow:0 3px 10px rgba(0,0,0,0.85);}" +
        ".v92-k-word.past{color:#fef3c7;opacity:0.94;}" +
        ".v92-k-word.active{color:#fcd34d;opacity:1;transform:scale(1.06);" +
        "text-shadow:0 0 18px rgba(252,211,77,0.65),0 3px 10px rgba(0,0,0,0.9);}";
    }
    (document.head || document.documentElement).appendChild(st);
  }

  function hideLegacySubtitles() {
    var sels = [
      "#subtitle", "#subtitles", "#caption", "#captions", "#sub-text", "#subtitle-box",
      ".subtitle", ".subtitles", ".subtitle-box", ".caption-box", ".sub-overlay", "[data-subtitle]"
    ];
    for (var i = 0; i < sels.length; i++) {
      var els = document.querySelectorAll(sels[i]);
      for (var j = 0; j < els.length; j++) {
        if (els[j].id !== "v92-karaoke-wrap" && !els[j].closest("#v92-karaoke-wrap")) {
          els[j].style.visibility = "hidden";
          els[j].style.opacity = "0";
        }
      }
    }
  }

  var wrapEl = null;
  var pillEl = null;
  var lastSceneId = -1;
  var lastPageIdx = -1;
  var cachedPages = [];
  var wordSpans = [];

  function ensureDOM() {
    if (wrapEl && document.body && document.body.contains(wrapEl)) return;
    wrapEl = document.getElementById("v92-karaoke-wrap");
    if (!wrapEl) {
      wrapEl = document.createElement("div");
      wrapEl.id = "v92-karaoke-wrap";
      pillEl = document.createElement("div");
      pillEl.className = "v92-k-pill";
      wrapEl.appendChild(pillEl);
      if (document.body) document.body.appendChild(wrapEl);
    } else {
      pillEl = wrapEl.querySelector(".v92-k-pill") || wrapEl;
    }
  }

  function findScene(t) {
    for (var i = 0; i < SCENES.length; i++) {
      if (t >= SCENES[i].start && t < SCENES[i].end) return SCENES[i];
    }
    if (t >= SCENES[SCENES.length - 1].start && t <= SCENES[SCENES.length - 1].end + 0.5) {
      return SCENES[SCENES.length - 1];
    }
    return null;
  }

  function buildWordPages(words, maxChars) {
    var cap = maxChars || 44;
    var pages = [];
    var cur = [];
    var curLen = 0;
    for (var i = 0; i < words.length; i++) {
      var w = String((words[i] && words[i].w) || "");
      var wLen = w.length;
      if (cur.length && (curLen + wLen > cap)) {
        pages.push(cur);
        cur = [words[i]];
        curLen = w.length;
      } else {
        cur.push(words[i]);
        curLen += wLen;
      }
    }
    if (cur.length) pages.push(cur);
    return pages.length ? pages : [words];
  }

  function findPageIndex(pages, t) {
    for (var p = 0; p < pages.length; p++) {
      var pg = pages[p];
      if (!pg || !pg.length) continue;
      var firstS = Number(pg[0].s) || 0;
      var lastE = Number(pg[pg.length - 1].e) || firstS;
      if (t < firstS) return p;
      if (t >= firstS && t < lastE) return p;
    }
    return Math.max(0, pages.length - 1);
  }

  function renderKaraokeAt(tSec) {
    var t = Number(tSec) || 0;
    ensureDOM();
    if (!wrapEl || !pillEl) return;

    var sc = findScene(t);
    if (!sc || ((!sc.words || !sc.words.length) && !sc.text)) {
      wrapEl.style.opacity = "0";
      return;
    }
    wrapEl.style.opacity = "1";

    if (sc.id !== lastSceneId) {
      lastSceneId = sc.id;
      lastPageIdx = -1;
      var rawWords = (sc.words && sc.words.length) ? sc.words : [{ w: sc.text, s: sc.start, e: sc.end }];
      cachedPages = buildWordPages(rawWords, 44);
    }

    var pageIdx = findPageIndex(cachedPages, t);
    if (pageIdx !== lastPageIdx) {
      lastPageIdx = pageIdx;
      pillEl.innerHTML = "";
      wordSpans = [];
      var words = cachedPages[pageIdx] || [];
      for (var i = 0; i < words.length; i++) {
        var sp = document.createElement("span");
        sp.className = "v92-k-word";
        var txtChunk = String(words[i].w || "");
        sp.textContent = (i === words.length - 1) ? txtChunk.replace(/\s+$/, "") : txtChunk;
        pillEl.appendChild(sp);
        wordSpans.push({ el: sp, s: words[i].s, e: words[i].e });
      }
    }

    for (var k = 0; k < wordSpans.length; k++) {
      var item = wordSpans[k];
      if (t >= item.s && t < item.e) {
        item.el.className = "v92-k-word active";
      } else if (t >= item.e) {
        item.el.className = "v92-k-word past";
      } else {
        item.el.className = "v92-k-word";
      }
    }
  }

  function getTimelineSec() {
    if (typeof window.__HF_TIME__ === "number") return window.__HF_TIME__;
    if (window.gsap && window.gsap.globalTimeline) {
      var gt = window.gsap.globalTimeline.time();
      if (typeof gt === "number" && gt >= 0) return gt;
    }
    if (window.__V92_KT0__ == null) window.__V92_KT0__ = performance.now();
    return (performance.now() - window.__V92_KT0__) / 1000;
  }

  window.__V92_KARAOKE_AT__ = renderKaraokeAt;

  function boot() {
    ensureStyles();
    hideLegacySubtitles();
    ensureDOM();
    renderKaraokeAt(0);
    if (window.gsap && window.gsap.ticker) {
      window.gsap.ticker.add(function () {
        renderKaraokeAt(getTimelineSec());
      });
    } else {
      (function loop() {
        renderKaraokeAt(getTimelineSec());
        requestAnimationFrame(loop);
      })();
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
