/* Feature Intro Modal (2026-12-08, Pankaj).
   OxyIntro.run(feature, slides, opts) -> Promise, resolves when the modal closes
   (or straight away if this user already clicked "Accept and Close").
   slides: [{ title, text, points: [..], visual: '<html>' }]   (static markup only)
   opts.accent: 'navy' (default) | 'forest'
   Last slide: "Show Next Time" (shows again next time) / "Accept and Close"
   (POST /feature-intro/<feature>/accept, never shown again for this user).
   Skip, X and Esc behave like Show Next Time. */
(function () {
  var accepted = {};   // feature -> true once accepted on this page
  function csrf() { var m = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/); return m ? decodeURIComponent(m[1]) : ''; }
  function el(tag, cls, txt) { var e = document.createElement(tag); if (cls) e.className = cls; if (txt != null) e.textContent = txt; return e; }

  function needed(feature) {
    if (accepted[feature]) return Promise.resolve(false);
    return fetch('/feature-intro/' + encodeURIComponent(feature), { credentials: 'same-origin', headers: { 'Accept': 'application/json' } })
      .then(function (r) { return r.ok ? r.json() : { show: false }; })
      .then(function (d) { if (!d.show) accepted[feature] = true; return !!d.show; })
      .catch(function () { return false; });   // never block the feature on a network hiccup
  }

  function accept(feature) {
    accepted[feature] = true;
    var fd = new FormData(); fd.append('csrf_token', csrf());
    fetch('/feature-intro/' + encodeURIComponent(feature) + '/accept',
      { method: 'POST', body: fd, credentials: 'same-origin', headers: { 'X-CSRF-Token': csrf() } }).catch(function () {});
  }

  function show(feature, slides, opts) {
    opts = opts || {};
    return new Promise(function (resolve) {
      var n = slides.length, i = 0, lastFocus = document.activeElement;
      var wrap = el('div', 'fi-wrap');
      var modal = el('div', 'fi-modal' + (opts.accent === 'forest' ? ' fi-forest' : ''));
      modal.setAttribute('role', 'dialog'); modal.setAttribute('aria-modal', 'true'); modal.setAttribute('aria-label', opts.label || 'What’s new');
      var vis = el('div', 'fi-vis'), track = el('div', 'fi-track');
      slides.forEach(function (s) { var p = el('div', 'fi-pane'); p.innerHTML = s.visual || ''; track.appendChild(p); });
      vis.appendChild(track);
      var side = el('div', 'fi-side');
      var x = el('button', 'fi-x'); x.type = 'button'; x.setAttribute('aria-label', 'Close'); x.innerHTML = '<i class="bi bi-x-lg"></i>';
      var step = el('div', 'fi-step'), prog = el('div', 'fi-prog');
      for (var k = 0; k < n; k++) prog.appendChild(el('span'));
      var h = el('h2'), p = el('p'), ul = el('ul');
      var ft = el('div', 'fi-ft');
      function btn(cls, label) { var b = el('button', 'fi-btn ' + cls); b.type = 'button'; b.innerHTML = label; ft.appendChild(b); return b; }
      var bSkip = btn('fi-bl', 'Skip tour'), bBack = btn('fi-bo fi-ml', 'Back'), bNext = btn('fi-bp', 'Next <i class="bi bi-arrow-right"></i>');
      var bLater = btn('fi-bo fi-ml', 'Show Next Time'), bOk = btn('fi-bp', 'Accept and Close');
      side.appendChild(x); side.appendChild(step); side.appendChild(prog); side.appendChild(h); side.appendChild(p); side.appendChild(ul); side.appendChild(ft);
      modal.appendChild(vis); modal.appendChild(side); wrap.appendChild(modal);

      function render() {
        var s = slides[i], last = i === n - 1;
        track.style.transform = 'translateX(' + (-100 * i) + '%)';
        step.textContent = 'STEP ' + (i + 1) + ' OF ' + n;
        [].forEach.call(prog.children, function (sp, j) { sp.classList.toggle('on', j <= i); });
        h.textContent = s.title; p.textContent = s.text || '';
        ul.textContent = '';
        (s.points || []).forEach(function (t) { var li = el('li'); li.innerHTML = '<i class="bi bi-check"></i>'; li.appendChild(document.createTextNode(t)); ul.appendChild(li); });
        bSkip.classList.toggle('fi-hide', last); bNext.classList.toggle('fi-hide', last);
        bBack.classList.toggle('fi-hide', last || i === 0);
        bNext.classList.toggle('fi-ml', i === 0);
        bLater.classList.toggle('fi-hide', !last); bOk.classList.toggle('fi-hide', !last);
        (last ? bOk : bNext).focus();
      }
      function done(ok) {
        if (ok) accept(feature);
        document.removeEventListener('keydown', onKey, true);
        wrap.classList.remove('fi-in');
        setTimeout(function () { wrap.remove(); if (lastFocus && lastFocus.focus) lastFocus.focus(); resolve(ok); }, 180);
      }
      function onKey(e) {
        if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); done(false); }
        else if (e.key === 'ArrowRight' && i < n - 1) { i++; render(); }
        else if (e.key === 'ArrowLeft' && i > 0) { i--; render(); }
        else if (e.key === 'Tab') {   // keep focus inside the modal
          var f = [].filter.call(modal.querySelectorAll('button'), function (b) { return !b.classList.contains('fi-hide'); });
          if (!f.length) return;
          var a = f.indexOf(document.activeElement);
          if (e.shiftKey && a <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
          else if (!e.shiftKey && a === f.length - 1) { e.preventDefault(); f[0].focus(); }
        }
      }
      bNext.addEventListener('click', function () { if (i < n - 1) { i++; render(); } });
      bBack.addEventListener('click', function () { if (i > 0) { i--; render(); } });
      bSkip.addEventListener('click', function () { done(false); });
      x.addEventListener('click', function () { done(false); });
      bLater.addEventListener('click', function () { done(false); });
      bOk.addEventListener('click', function () { done(true); });
      document.addEventListener('keydown', onKey, true);
      document.body.appendChild(wrap);
      requestAnimationFrame(function () { wrap.classList.add('fi-in'); });
      render();
    });
  }

  var busy = false;
  window.OxyIntro = {
    run: function (feature, slides, opts) {
      if (busy) return Promise.resolve(false);
      busy = true;
      return needed(feature).then(function (yes) { return yes ? show(feature, slides, opts) : false; })
        .then(function (r) { busy = false; return r; }, function () { busy = false; return false; });
    },
    show: show
  };
})();
