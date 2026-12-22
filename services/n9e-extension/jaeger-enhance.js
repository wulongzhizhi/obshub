/**
 * ObsHub Jaeger UI Time Display Enhancement (v0.2.0)
 *
 * Pure in-place text formatting (ZERO DOM layout changes):
 *   1. Converts 12-hour am/pm timestamps (including React-split "2:09:08", "\u00a0", "pm") to 24-hour format (UTC+8).
 *   2. Translates coarse English relative times ("Today", "Yesterday", "an hour ago") to exact Chinese relative times.
 */
(function () {
  "use strict";
  if (window.__obshubJaegerEnhanced) return;
  window.__obshubJaegerEnhanced = true;

  var traceTimeMap = new Map(); // traceID -> maxStartTimeMs

  function pad(n) {
    return String(n).padStart(2, "0");
  }

  function fmtRelativeCn(ms) {
    if (!ms) return "-";
    var diffSec = Math.max(0, Math.floor((Date.now() - ms) / 1000));
    if (diffSec < 60) return "刚刚";
    var mins = Math.floor(diffSec / 60);
    if (mins < 60) return mins + " 分钟前";
    var hrs = Math.floor(mins / 60);
    var remMins = mins % 60;
    if (hrs < 24) return remMins > 0 ? hrs + " 小时 " + remMins + " 分钟前" : hrs + " 小时前";
    return Math.floor(hrs / 24) + " 天前";
  }

  function convert12hTo24h(str) {
    return str.replace(/\b(0?[1-9]|1[0-2]):([0-5]\d)(?::([0-5]\d))?[\s\u00a0]*(am|pm)\b/gi, function (_, h, m, s, ap) {
      var hour = parseInt(h, 10);
      var isPm = ap.toLowerCase() === "pm";
      if (isPm && hour < 12) hour += 12;
      if (!isPm && hour === 12) hour = 0;
      return pad(hour) + ":" + m + (s !== undefined ? ":" + s : "");
    });
  }

  function translateRelativeEn(str) {
    var s = str.trim();
    if (/^a few seconds ago$/i.test(s)) return "刚刚";
    if (/^a minute ago$/i.test(s)) return "1 分钟前";
    if (/^an hour ago$/i.test(s)) return "约 1 小时前";
    if (/^a day ago$/i.test(s)) return "1 天前";
    var m = s.match(/^(\d+)\s+(seconds?|minutes?|hours?|days?)\s+ago$/i);
    if (!m) return str;
    var n = m[1];
    var unit = m[2].toLowerCase();
    if (unit.startsWith("second")) return n + " 秒前";
    if (unit.startsWith("minute")) return n + " 分钟前";
    if (unit.startsWith("hour")) return n + " 小时前";
    if (unit.startsWith("day")) return n + " 天前";
    return str;
  }

  // Intercept /jaeger/api/traces purely to read exact trace timestamps (no UI injection)
  var origFetch = window.fetch;
  if (origFetch) {
    window.fetch = function (input) {
      var url = typeof input === "string" ? input : (input && input.url) || "";
      var p = origFetch.apply(this, arguments);
      if (url.indexOf("/jaeger/api/traces") !== -1) {
        p.then(function (resp) {
          resp.clone().json().then(function (body) {
            var items = (body && body.data) || [];
            items.forEach(function (t) {
              if (!t || !t.traceID || !Array.isArray(t.spans) || !t.spans.length) return;
              var maxUs = 0;
              for (var i = 0; i < t.spans.length; i++) {
                if (t.spans[i].startTime > maxUs) maxUs = t.spans[i].startTime;
              }
              if (maxUs > 0) traceTimeMap.set(t.traceID, Math.floor(maxUs / 1000));
            });
            setTimeout(applyInPlaceFormatting, 60);
          }).catch(function () {});
        }).catch(function () {});
      }
      return p;
    };
  }

  function applyInPlaceFormatting() {
    var root = document.querySelector("main") || document.body;
    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
    var node;
    while ((node = walker.nextNode())) {
      var pe = node.parentElement;
      if (!pe || (pe.closest && pe.closest("script, style"))) continue;
      var orig = node.nodeValue;
      if (!orig) continue;

      if (/[\s\u00a0]*(?:am|pm)\b/i.test(orig) || /\b(?:Today|Yesterday|ago)\b/i.test(orig)) {
        var next = convert12hTo24h(orig);
        next = next.replace(/\bToday\b/g, "今天").replace(/\bYesterday\b/g, "昨天");
        next = translateRelativeEn(next);
        if (node.nodeValue !== next) node.nodeValue = next;
      } else if (/^\s*(0?[1-9]|1[0-2]):([0-5]\d)(?::([0-5]\d))?\s*$/.test(orig)) {
        // React splits "2:09:08", "\u00a0", and "pm" across adjacent Text nodes
        var sib = node.nextSibling;
        var skippedWs = [];
        while (sib && (sib.nodeType === 8 || (sib.nodeType === 3 && /^[\s\u00a0]*$/.test(sib.nodeValue || "")))) {
          if (sib.nodeType === 3) skippedWs.push(sib);
          sib = sib.nextSibling;
        }
        if (sib && sib.nodeType === 3 && /^[\s\u00a0]*(am|pm)\b/i.test(sib.nodeValue || "")) {
          node.nodeValue = convert12hTo24h(orig + " " + sib.nodeValue);
          skippedWs.forEach(function (w) { w.nodeValue = ""; });
          sib.nodeValue = sib.nodeValue.replace(/^[\s\u00a0]*(am|pm)\b/i, "");
        }
      }
    }

    // Refine relative time per trace card using exact startTime from API
    document.querySelectorAll("a[href*='/trace/']").forEach(function (a) {
      var m = (a.getAttribute("href") || "").match(/\/trace\/([a-f0-9]+)/i);
      if (!m) return;
      var ms = traceTimeMap.get(m[1]);
      if (!ms) return;
      var w = document.createTreeWalker(a, NodeFilter.SHOW_TEXT, null);
      var tn;
      while ((tn = w.nextNode())) {
        if (/(ago|分钟前|小时前|刚刚|天前)/.test(tn.nodeValue || "")) {
          var exact = fmtRelativeCn(ms);
          if (tn.nodeValue !== exact) tn.nodeValue = exact;
        }
      }
    });
  }

  var scheduled = false;
  function scheduleFormat() {
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(function () {
      scheduled = false;
      applyInPlaceFormatting();
    });
  }

  var observer = new MutationObserver(scheduleFormat);
  function init() {
    observer.observe(document.body, { childList: true, subtree: true });
    scheduleFormat();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
