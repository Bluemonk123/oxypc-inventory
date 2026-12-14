/* Download progress toast (2026-12-14, Pankaj: option C, no timer).
 *
 * window.oxyDownload(url, {method, body}) fetches a file and shows ONE toast
 * at the top centre while it is made:
 *   Step 1 of 3 · Preparing your file   (server is building it; bar eases forward)
 *   Step 2 of 3 · Downloading           (real % when the size is known)
 *   Step 3 of 3 · Saving
 * then the blue toast closes and the usual green "done" toast shows, so the two
 * bars never overlap. Used for every export / download: table exports
 * (Excel / CSV), PDFs (barcodes, quotes, GRN…) and backups.
 *
 * Fallbacks, so a download never breaks because of this:
 *  - very large files (over BIG bytes, e.g. a backup) go to the browser's own
 *    download manager once the server has the file ready;
 *  - a page instead of a file (login page, error page) opens normally;
 *  - a PDF meant to be viewed (no "attachment") opens in this tab.
 */
(function () {
  'use strict';
  var BIG = 150 * 1024 * 1024;
  var STEPS = ['Preparing your file', 'Downloading', 'Saving'];

  function box() {
    var c = document.getElementById('centerToastContainer');
    if (!c) {
      c = document.createElement('div');
      c.id = 'centerToastContainer';
      c.className = 'toast-container position-fixed top-0 start-50 translate-middle-x p-3';
      c.style.zIndex = '1095';
      c.setAttribute('aria-live', 'polite');
      document.body.appendChild(c);
    }
    return c;
  }

  function makeToast() {
    var el = document.createElement('div');
    el.className = 'oxy-dl mb-2';
    el.setAttribute('role', 'status');
    el.innerHTML =
      '<div class="oxy-dl-row"><span class="oxy-dl-spin" aria-hidden="true"></span>' +
      '<div class="oxy-dl-txt"><div class="oxy-dl-title">Report is generating, please be patient</div>' +
      '<div class="oxy-dl-sub"></div></div></div>' +
      '<div class="oxy-dl-track"><div class="oxy-dl-bar"></div></div>';
    box().appendChild(el);
    var sub = el.querySelector('.oxy-dl-sub'), bar = el.querySelector('.oxy-dl-bar');
    var t = {
      step: function (n, extra) {
        sub.textContent = 'Step ' + n + ' of 3 · ' + STEPS[n - 1] + (extra ? ' ' + extra : '');
      },
      pct: function (p) { bar.style.width = Math.max(3, Math.min(100, p)).toFixed(1) + '%'; },
      title: function (s) { el.querySelector('.oxy-dl-title').textContent = s; },
      sub: function (s) { sub.textContent = s; },
      close: function () { el.classList.add('oxy-dl-out'); setTimeout(function () { el.remove(); }, 300); }
    };
    t.step(1); t.pct(3);
    return t;
  }

  function fileName(cd, url) {
    var m = /filename\*\s*=\s*(?:utf-8|UTF-8)''([^;]+)/.exec(cd || '');
    if (m) { try { return decodeURIComponent(m[1].replace(/"/g, '')); } catch (e) {} }
    m = /filename\s*=\s*"?([^";]+)"?/i.exec(cd || '');
    if (m) return m[1].trim();
    try { return decodeURIComponent(new URL(url, location.href).pathname.split('/').pop()) || 'download'; } catch (e) { return 'download'; }
  }

  function save(blob, name) {
    var u = URL.createObjectURL(blob), a = document.createElement('a');
    a.href = u; a.download = name; a.style.display = 'none'; a.setAttribute('data-no-progress', '');
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(u); }, 60000);
  }

  function done(msg, type) {
    if (window.showTopToast) window.showTopToast(type || 'success', msg);
  }

  var DL_RE = /[\/_-](export|download)|[?&](export|format)=|\.(csv|xlsx|pdf|zip|gz|enc)(\?|$)/i;
  window.oxyIsDownloadUrl = function (u) {
    u = typeof u === 'string' ? u : (u && u.url) || '';
    if (!u || /^(blob|data):/i.test(u)) return false;
    try { var x = new URL(u, location.href); if (x.origin !== location.origin) return false; return DL_RE.test(x.pathname + x.search); }
    catch (e) { return false; }
  };

  /* Pages with their own fetch() + Blob export (All Inventory, Lots, Ready list…):
     base.html's fetch wrapper hands such calls here, so they get the same toast.
     The page keeps doing the saving; we follow its fetch and its r.blob(). */
  window.oxyWatchDownload = function (p) {
    var t = makeToast(), started = Date.now(), phase = 1, closed = false;
    var tick = setInterval(function () {
      if (phase !== 1) return;
      t.pct(3 + 57 * (1 - Math.exp(-(Date.now() - started) / 10000)));
    }, 200);
    function end(ok, name) {
      if (closed) return; closed = true; clearInterval(tick);
      if (ok) { t.step(3); t.pct(100); setTimeout(function () { t.close(); done(name ? 'File downloaded: ' + name : 'File downloaded'); }, 400); }
      else t.close();
    }
    return p.then(function (r) {
      var cd = (r && r.headers && r.headers.get('content-disposition')) || '';
      if (!r || !r.ok || !/attachment/i.test(cd)) { end(false); return r; }
      phase = 2; clearInterval(tick); t.step(2);
      var name = fileName(cd, r.url);
      var creep = setInterval(function () { if (!closed) t.pct(60 + 35 * (1 - Math.exp(-(Date.now() - started) / 15000))); }, 300);
      ['blob', 'arrayBuffer', 'text'].forEach(function (k) {
        var orig = r[k] && r[k].bind(r);
        if (!orig) return;
        r[k] = function () {
          return orig().then(function (v) { clearInterval(creep); end(true, name); return v; },
                             function (e) { clearInterval(creep); end(false); throw e; });
        };
      });
      setTimeout(function () { clearInterval(creep); end(false); }, 10 * 60 * 1000);   // page never read it
      return r;
    }, function (e) { end(false); throw e; });
  };

  /* A long action that ends in a page reload (e.g. Backup now): the same blue box,
     no steps, until the page comes back with its green message. Forms opt in with
     data-busy-toast="Title" (and optional data-busy-sub="line"). */
  document.addEventListener('submit', function (e) {
    var f = e.target;
    if (!f || !f.hasAttribute || !f.hasAttribute('data-busy-toast')) return;
    window.__oxyBusyToast = true;
    setTimeout(function () {
      if (e.defaultPrevented) { window.__oxyBusyToast = false; return; }
      var t = makeToast(), started = Date.now();
      t.title(f.getAttribute('data-busy-toast'));
      t.sub(f.getAttribute('data-busy-sub') || 'Please be patient');
      setInterval(function () { t.pct(3 + 92 * (1 - Math.exp(-(Date.now() - started) / 40000))); }, 300);
    }, 0);
  });

  window.oxyDownload = function (url, opts) {
    opts = opts || {};
    var method = (opts.method || 'GET').toUpperCase();
    if (!window.fetch || !window.URL || !URL.createObjectURL) { location.href = url; return; }
    var t = makeToast(), started = Date.now(), phase = 1, ctrl = new AbortController();
    // Step 1: the server is building the file. We can't see its progress, so the
    // bar eases towards 60 % and never stops moving.
    var tick = setInterval(function () {
      if (phase !== 1) return;
      var s = (Date.now() - started) / 1000;
      t.pct(3 + 57 * (1 - Math.exp(-s / 10)));
    }, 200);
    function stop() { clearInterval(tick); }

    fetch(url, { method: method, body: method === 'GET' ? undefined : opts.body,
                 credentials: 'same-origin', signal: ctrl.signal, oxyNoBar: true })
      .then(function (r) {
        var ct = (r.headers.get('content-type') || '').toLowerCase();
        var cd = r.headers.get('content-disposition') || '';
        var attach = /attachment/i.test(cd);
        if (!r.ok) {
          stop(); t.close(); ctrl.abort();
          done(r.status === 403 ? "You don't have access to this file." : "Couldn't make the file. Try again.", 'danger');
          return;
        }
        if (!attach && ct.indexOf('text/html') === 0) {      // a page, not a file (e.g. signed out)
          stop(); t.close(); ctrl.abort();
          if (method === 'GET') location.href = url; else done("Couldn't make the file. Try again.", 'danger');
          return;
        }
        var total = parseInt(r.headers.get('content-length') || '0', 10);
        if (method === 'GET' && total > BIG) {               // e.g. a backup: let the browser fetch it
          stop(); ctrl.abort();
          t.step(2, '(in your browser)'); t.pct(100);
          var a = document.createElement('a'); a.href = url; a.setAttribute('download', ''); a.setAttribute('data-no-progress', '');
          document.body.appendChild(a); a.click(); a.remove();
          setTimeout(function () { t.close(); done("Download started. See your browser's downloads."); }, 1200);
          return;
        }
        phase = 2; stop(); t.step(2);
        var base = 60;
        var got = 0, parts = [];
        var finish = function (blob) {
          phase = 3; t.step(3); t.pct(100);
          var name = fileName(cd, url);
          if (!attach && ct.indexOf('pdf') !== -1) { location.href = URL.createObjectURL(blob); t.close(); return; }
          save(blob, name);
          setTimeout(function () { t.close(); done('File downloaded: ' + name); }, 400);
        };
        if (!r.body || !r.body.getReader) return r.blob().then(finish);
        var rd = r.body.getReader();
        var pump = function () {
          return rd.read().then(function (x) {
            if (x.done) return finish(new Blob(parts, { type: ct || 'application/octet-stream' }));
            parts.push(x.value); got += x.value.length;
            // Real progress when the size is known (gzip can make it overshoot: capped).
            if (total) t.pct(base + 38 * Math.min(1, got / total));
            else t.pct(base + 38 * (1 - Math.exp(-got / 4e6)));
            return pump();
          });
        };
        return pump();
      })
      .catch(function (e) {
        stop();
        if (e && e.name === 'AbortError') return;
        t.close(); done("Couldn't download the file. Check the connection and try again.", 'danger');
      });
  };

  /* form.submit() from page scripts skips the submit event, so export forms sent
     that way (Sales list, Credit notes, Model cards…) are caught here. */
  var origSubmit = HTMLFormElement.prototype.submit;
  HTMLFormElement.prototype.submit = function () {
    var f = this, act = f.getAttribute('action') || '';
    if ((!f.target || f.target === '_self') && !f.hasAttribute('data-no-progress') && window.oxyIsDownloadUrl(f.action) && DL_RE.test(act)) {
      var tok = (document.cookie.match(/(?:^|;)\s*csrf_token=([^;]*)/) || [])[1];
      var inp = f.querySelector('input[name="csrf_token"]');
      if ((f.getAttribute('method') || 'get').toLowerCase() === 'post' && tok && inp) inp.value = decodeURIComponent(tok);
      var fd = new FormData(f);
      if ((f.getAttribute('method') || 'get').toLowerCase() === 'get') {
        var u = new URL(f.action, location.href); fd.forEach(function (v, k) { if (typeof v === 'string') u.searchParams.append(k, v); });
        window.oxyDownload(u.toString());
      } else {
        window.oxyDownload(f.action, { method: 'POST', body: fd });
      }
      return;
    }
    return origSubmit.apply(f, arguments);
  };
})();
