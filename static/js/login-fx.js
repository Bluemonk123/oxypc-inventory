/* Login card animation (2026-12-09, Pankaj) — see static/css/login-fx.css.
   window.loginFx.intro()  : on load, tiny sparkles fall in while the card forms top-down
   window.loginFx.outro(n) : card dissolves top-down into falling sparkles, "Welcome"; resolves when done */
(function () {
  var reduce = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;
  var card = document.querySelector('.login-card'), logo = document.querySelector('.login-logo');
  var cv, ctx, parts = [], raf = 0;
  var COLORS = ['#7fdcff', '#bfe9ff', '#ffffff', '#5eead4', '#a78bfa'];

  function canvas() {
    if (cv) return;
    cv = document.createElement('canvas'); cv.className = 'lfx-canvas'; cv.setAttribute('aria-hidden', 'true');
    document.body.appendChild(cv); ctx = cv.getContext('2d'); size(); window.addEventListener('resize', size);
  }
  function size() { var d = window.devicePixelRatio || 1; cv.width = innerWidth * d; cv.height = innerHeight * d; ctx.setTransform(d, 0, 0, d, 0, 0); }
  function loop() {
    ctx.clearRect(0, 0, innerWidth, innerHeight);
    var alive = 0, now = performance.now();
    parts.forEach(function (p) {
      var t = (now - p.t0) / p.dur; if (t < 0) { alive++; return; } if (t > 1) return; alive++;
      var e = p.ease(t);
      var x = p.x0 + (p.x1 - p.x0) * e, y = p.y0 + (p.y1 - p.y0) * e;
      var a = p.fadeIn ? Math.min(1, t * 3) * (1 - Math.max(0, t - .75) * 4) : (1 - t);
      ctx.globalAlpha = Math.max(0, a); ctx.fillStyle = p.c;
      ctx.shadowColor = p.c; ctx.shadowBlur = 3;
      ctx.beginPath(); ctx.arc(x, y, p.r * (p.fadeIn ? 1 : 1 - t * .5), 0, 6.283); ctx.fill();
    });
    ctx.globalAlpha = 1; ctx.shadowBlur = 0;
    if (alive) raf = requestAnimationFrame(loop); else { raf = 0; ctx.clearRect(0, 0, innerWidth, innerHeight); }
  }
  function run() { if (!raf) raf = requestAnimationFrame(loop); }
  var easeOut = function (t) { return 1 - Math.pow(1 - t, 3); }, easeIn = function (t) { return t * t; };

  function intro() {
    if (!card || reduce) return;
    card.classList.add('lfx-in'); if (logo) logo.classList.add('lfx-in');
    card.addEventListener('animationend', function f(e) { if (e.target === card) { card.classList.remove('lfx-in'); card.removeEventListener('animationend', f); } });
    canvas();
    var r = card.getBoundingClientRect(), now = performance.now(), n = Math.min(260, Math.round(r.width * r.height / 900));
    for (var i = 0; i < n; i++) {
      var tx = r.left + Math.random() * r.width, ty = r.top + Math.random() * r.height;
      var ang = Math.random() * 6.283, dist = 120 + Math.random() * 260;
      parts.push({ x0: tx + Math.cos(ang) * dist, y0: ty - 80 - Math.random() * 220, x1: tx, y1: ty, r: .35 + Math.random() * .55,
                   c: COLORS[i % COLORS.length], t0: now + (ty - r.top) / r.height * 450 + Math.random() * 150, dur: 700 + Math.random() * 500, ease: easeOut, fadeIn: true });
    }
    run();
  }

  function outro(name) {
    return new Promise(function (done) {
      if (!card) return done();
      if (reduce) { card.classList.add('lfx-out'); return setTimeout(done, 200); }
      canvas();
      var r = card.getBoundingClientRect(), now = performance.now(), n = Math.min(420, Math.round(r.width * r.height / 550));
      for (var i = 0; i < n; i++) {
        var fy = Math.random();                       // 0 = top of the card (dissolves top-down)
        var x = r.left + Math.random() * r.width, y = r.top + fy * r.height;
        parts.push({ x0: x, y0: y, x1: x + (Math.random() - .5) * 120, y1: y + 140 + Math.random() * 240, r: .35 + Math.random() * .65,
                     c: COLORS[i % COLORS.length], t0: now + fy * 700 + Math.random() * 120, dur: 900 + Math.random() * 700, ease: easeIn, fadeIn: false });
      }
      run();
      card.classList.add('lfx-out'); if (logo) logo.classList.add('lfx-out');
      var w = document.createElement('div'); w.className = 'lfx-welcome';
      w.textContent = 'Welcome';   // the username is often a login id, so no name here
      var s = document.createElement('small'); s.textContent = 'Opening Inventory Lifecycle…'; w.appendChild(s);
      document.body.appendChild(w);
      setTimeout(done, 1500);
    });
  }
  window.loginFx = { intro: intro, outro: outro };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', intro); else intro();
})();
