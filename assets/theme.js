/* Theme switch: Auto (follows the computer), Light or Dark. The choice is remembered in this browser. */
(function () {
  "use strict";
  var KEY = "vt_theme", root = document.documentElement;
  var mq = window.matchMedia ? matchMedia("(prefers-color-scheme: dark)") : null;
  function mode() { try { var v = localStorage.getItem(KEY); return v === "light" || v === "dark" ? v : "auto"; } catch (e) { return "auto"; } }
  function apply() { var m = mode(); root.setAttribute("data-theme", m === "auto" ? (mq && mq.matches ? "dark" : "light") : m); root.setAttribute("data-mode", m); }
  apply();
  if (mq && mq.addEventListener) mq.addEventListener("change", apply);

  var ICON = {
    auto: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/></svg>',
    light: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>',
    dark: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>'
  };
  var LABEL = { auto: "Auto (match this computer)", light: "Light", dark: "Dark" };
  function init() {
    var bar = document.querySelector(".topbar");
    if (!bar || bar.querySelector(".themeseg")) return;
    var box = document.createElement("div"); box.className = "themeseg"; box.setAttribute("role", "group"); box.setAttribute("aria-label", "Colour theme");
    var btns = {};
    ["auto", "light", "dark"].forEach(function (m) {
      var b = document.createElement("button"); b.type = "button"; b.innerHTML = ICON[m]; b.title = LABEL[m]; b.setAttribute("aria-label", LABEL[m]);
      b.addEventListener("click", function () {
        try { if (m === "auto") localStorage.removeItem(KEY); else localStorage.setItem(KEY, m); } catch (e) {}
        apply(); paint();
      });
      btns[m] = b; box.appendChild(b);
    });
    function paint() { var cur = mode(); for (var m in btns) { btns[m].setAttribute("aria-pressed", m === cur ? "true" : "false"); btns[m].className = m === cur ? "on" : ""; } }
    paint(); bar.appendChild(box);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();

/* Animated finance backdrop: drifting currency symbols and a scrolling candlestick / trend-line chart.
   Sits behind the page, ignores the mouse, pauses when the tab is hidden and stays still if the
   computer asks for reduced motion. */
(function () {
  "use strict";
  if (window.__vtBg) return; window.__vtBg = true;
  var reduce = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
  var cv, cx, W = 0, H = 0, dpr = 1, raf = 0, last = 0, cols = null, colT = 0;
  var GLYPHS = ["GST", "IGST", "CGST", "SGST", "₹", "₹"], parts = [], candles = [], CW = 16, shift = 0, walk = 0.5;

  function colors() {
    var cs = getComputedStyle(document.documentElement);
    var dark = document.documentElement.getAttribute("data-theme") === "dark";
    cols = { a: cs.getPropertyValue("--brand2").trim() || "#4B44C8", b: cs.getPropertyValue("--accent").trim() || "#F2A33A",
      up: dark ? "#6FD6B0" : "#1B9E77", dn: dark ? "#FF9A92" : "#C9443B", dark: dark };
  }
  function rnd(a, b) { return a + Math.random() * (b - a); }
  function nextCandle() {
    var o = walk; walk = Math.min(.92, Math.max(.08, walk + rnd(-.09, .095) + (.5 - walk) * .03));
    var c = walk; return { o: o, c: c, h: Math.max(o, c) + rnd(0, .05), l: Math.min(o, c) - rnd(0, .05) };
  }
  function resize() {
    dpr = Math.min(window.devicePixelRatio || 1, 2); W = window.innerWidth; H = window.innerHeight;
    cv.width = W * dpr; cv.height = H * dpr; cx.setTransform(dpr, 0, 0, dpr, 0, 0);
    var need = Math.ceil(W / CW) + 3; while (candles.length < need) candles.push(nextCandle());
    var n = Math.max(10, Math.min(26, Math.round(W / 70)));
    while (parts.length < n) parts.push({ g: GLYPHS[(Math.random() * GLYPHS.length) | 0], x: rnd(0, W), y: rnd(0, H), s: rnd(18, 46), v: rnd(10, 26), p: rnd(0, 6.3), a: rnd(.05, .11) });
  }
  function draw(t) {
    raf = requestAnimationFrame(draw);
    var dt = Math.min(.05, (t - last) / 1000 || .016); last = t;
    if (!cols || t - colT > 1000) { colors(); colT = t; }
    cx.clearRect(0, 0, W, H);
    var k = cols.dark ? 1.25 : 1;
    /* drifting symbols */
    cx.textAlign = "center"; cx.textBaseline = "middle";
    for (var i = 0; i < parts.length; i++) {
      var p = parts[i]; if (!reduce) { p.y -= p.v * dt; p.p += dt * .6; }
      if (p.y < -60) { p.y = H + 60; p.x = rnd(0, W); }
      cx.globalAlpha = p.a * k; cx.fillStyle = i % 3 === 0 ? cols.b : cols.a;
      cx.font = "700 " + p.s + "px Segoe UI, system-ui, sans-serif";
      cx.fillText(p.g, p.x + Math.sin(p.p) * 14, p.y);
    }
    /* scrolling candlesticks along the bottom */
    if (!reduce) { shift += 14 * dt; if (shift >= CW) { shift -= CW; candles.shift(); candles.push(nextCandle()); } }
    var base = H, top = H * .66, span = base - top - 12, mid = [];
    for (var j = 0; j < candles.length; j++) {
      var c = candles[j], x = j * CW - shift + CW / 2, up = c.c >= c.o;
      var yO = base - 6 - c.o * span, yC = base - 6 - c.c * span, yH = base - 6 - c.h * span, yL = base - 6 - c.l * span;
      cx.globalAlpha = .17 * k; cx.strokeStyle = cx.fillStyle = up ? cols.up : cols.dn; cx.lineWidth = 1.4;
      cx.beginPath(); cx.moveTo(x, yH); cx.lineTo(x, yL); cx.stroke();
      cx.fillRect(x - 4, Math.min(yO, yC), 8, Math.max(2, Math.abs(yO - yC)));
      mid.push([x, base - 6 - (c.o + c.c) / 2 * span]);
    }
    /* trend line with soft area under it */
    cx.beginPath(); for (var m = 0; m < mid.length; m++) m ? cx.lineTo(mid[m][0], mid[m][1]) : cx.moveTo(mid[m][0], mid[m][1]);
    cx.globalAlpha = .38 * k; cx.strokeStyle = cols.a; cx.lineWidth = 2.4; cx.lineJoin = "round"; cx.stroke();
    cx.lineTo(mid[mid.length - 1][0], base); cx.lineTo(mid[0][0], base); cx.closePath();
    var g = cx.createLinearGradient(0, top, 0, base); g.addColorStop(0, cols.a); g.addColorStop(1, "transparent");
    cx.globalAlpha = .12 * k; cx.fillStyle = g; cx.fill();
    cx.globalAlpha = 1;
    if (reduce) { cancelAnimationFrame(raf); raf = 0; }
  }
  function start() {
    cv = document.createElement("canvas"); cv.setAttribute("aria-hidden", "true");
    cv.style.cssText = "position:fixed;inset:0;width:100%;height:100%;z-index:-1;pointer-events:none";
    document.body.insertBefore(cv, document.body.firstChild); cx = cv.getContext("2d"); if (!cx) return;
    resize(); window.addEventListener("resize", resize);
    document.addEventListener("visibilitychange", function () { if (document.hidden) { cancelAnimationFrame(raf); raf = 0; } else if (!raf && !reduce) { last = performance.now(); raf = requestAnimationFrame(draw); } });
    document.addEventListener("click", function (e) { if (e.target.closest && e.target.closest(".themeseg")) cols = null; });
    raf = requestAnimationFrame(draw);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
})();
