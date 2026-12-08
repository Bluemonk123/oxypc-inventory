/* Glare sweep on tiles (2026-12-08, Pankaj) — a glossy light streak that sweeps across
   dark KPI tiles and tint tiles on hover, in the direction the pointer enters.
   Plain-JS port of React Bits "GlareHover" (MIT): hover mode, streak, rim glint, play once.
   Tiles get it automatically (TILE_SEL); any element can opt in with data-glare. */
(function () {
  'use strict';
  if (window.__oxGlare) return; window.__oxGlare = true;
  var TILE_SEL = '.dash-kpi, .lt-tile, .oxt-tile, .pipeline-tile, .pm-tile, .tc-kpi, [data-glare]';
  var OPT = { angle: -45, size: 50, softness: 0.6, duration: 800, color: '#ffffff' };
  var reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (reduced || !window.ResizeObserver) return;

  function smoother(t) { return t * t * t * (t * (t * 6 - 15) + 10); }
  function bump(t, c, h) { var d = Math.abs(t - c); return d >= h ? 0 : smoother(1 - d / h); }
  function gradient(opacity) {
    var stops = [];
    for (var i = 0; i <= 32; i++) {
      var t = i / 32, p = bump(t, 0.5, 0.06 + 0.16 * OPT.softness) + 0.32 * bump(t, 0.5, 0.5);
      var a = Math.round(Math.min(1, p * opacity) * 1000) / 10;
      stops.push('color-mix(in srgb, ' + OPT.color + ' ' + a + '%, transparent) ' + (t * 100).toFixed(1) + '%');
    }
    return 'linear-gradient(90deg, ' + stops.join(', ') + ')';
  }
  // a light tile needs a slightly brighter streak to show
  var G_DARK = gradient(0.5), R_DARK = gradient(0.9), G_LIGHT = gradient(0.75), R_LIGHT = gradient(1);
  function ease(t) { return (1 - Math.cos(Math.PI * t)) / 2; }
  function isDark(el) {
    var m = getComputedStyle(el).backgroundColor.match(/\d+(\.\d+)?/g);
    if (!m) return true;
    var lum = (0.299 * m[0] + 0.587 * m[1] + 0.114 * m[2]);
    return (m[3] === undefined || +m[3] > 0.3) ? lum < 150 : false;
  }

  function attach(root) {
    if (root.__glare) return; root.__glare = true;
    var cs = getComputedStyle(root);
    if (cs.position === 'static') root.style.position = 'relative';
    if (cs.overflow !== 'hidden') root.style.overflow = 'hidden';
    root.classList.add('ox-glare-host');
    var dark = isDark(root);
    var glare = document.createElement('span'); glare.className = 'ox-glare'; glare.setAttribute('aria-hidden', 'true');
    var band = document.createElement('span'); band.className = 'ox-glare-band'; band.style.background = dark ? G_DARK : G_LIGHT;
    var rim = document.createElement('span'); rim.className = 'ox-glare-rim';
    var rband = document.createElement('span'); rband.className = 'ox-glare-band'; rband.style.background = dark ? R_DARK : R_LIGHT;
    rim.appendChild(rband); glare.appendChild(band); glare.appendChild(rim); root.appendChild(glare);
    var g = { reach: 0, ux: 0, uy: -1, angle: OPT.angle }, st = { pos: -1e4, sweep: null }, raf = 0;
    function write() {
      var tr = 'translate(-50%, -50%) rotate(' + (g.angle - 90) + 'deg) translateX(' + st.pos.toFixed(2) + 'px)';
      band.style.transform = tr; rband.style.transform = tr;
    }
    function measure() {
      var w = root.clientWidth, h = root.clientHeight, r = OPT.angle * Math.PI / 180;
      g.ux = Math.sin(r); g.uy = -Math.cos(r);
      var diag = Math.hypot(w, h), b = Math.max(8, diag * OPT.size / 100);
      g.reach = (Math.abs(w * g.ux) + Math.abs(h * g.uy)) / 2 + b / 2 + 2;
      [band, rband].forEach(function (e) { e.style.width = b + 'px'; e.style.height = (diag + b) + 'px'; });
      if (!st.sweep) st.pos = st.pos > 0 ? g.reach : -g.reach;
      write();
    }
    function frame(now) {
      var s = st.sweep; if (!s) { raf = 0; return; }
      var t = Math.min(1, (now - s.start) / s.dur);
      st.pos = s.from + (s.to - s.from) * ease(t); write();
      if (t < 1) raf = requestAnimationFrame(frame); else { st.sweep = null; raf = 0; }
    }
    function sweep(sign) {
      if (!g.reach) measure();
      var end = sign * g.reach, from = st.sweep || Math.abs(st.pos) < g.reach ? st.pos : -end;
      if (from === end) return;
      st.sweep = { from: from, to: end, start: performance.now(), dur: Math.max(120, OPT.duration * Math.abs(end - from) / (2 * g.reach)) };
      if (!raf) raf = requestAnimationFrame(frame);
    }
    function along(e) {
      var rc = root.getBoundingClientRect();
      return (e.clientX - (rc.left + rc.width / 2)) * g.ux + (e.clientY - (rc.top + rc.height / 2)) * g.uy;
    }
    root.addEventListener('pointerenter', function (e) { if (e.pointerType !== 'touch') sweep(along(e) > 0 ? -1 : 1); });   // play once: in only
    new ResizeObserver(measure).observe(root);
  }

  function scan(ctx) { (ctx || document).querySelectorAll(TILE_SEL).forEach(attach); }
  function start() {
    scan();
    var pending = 0;   // tiles a page draws later (dashboards fill in after load)
    new MutationObserver(function () { if (pending) return; pending = setTimeout(function () { pending = 0; scan(); }, 250); })
      .observe(document.body, { childList: true, subtree: true });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
