/* Installable Inventory Lifecycle app (2026-12-09, Pankaj): registers /sw.js and,
   on phones and tablets, offers "Install Inventory Lifecycle".
   Android / Chrome: the browser's install prompt behind our Install button.
   iPhone / iPad (Safari): no prompt exists, so we show how to Add to Home Screen.
   "Not now" hides it for 14 days on this device; iPhone "Got it" for 180 days
   (Safari can't tell whether the app is already on the home screen).
   Never shown inside the installed app, nor when Chrome reports it installed. */
(function () {
  if ('serviceWorker' in navigator) {
    window.addEventListener('load', function () { navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(function () {}); });
  }
  // ── "Update available" in the installed app (2026-12-09, Pankaj) ──
  // The page knows the build it was loaded with (<meta name="oxy-build">);
  // every few minutes and whenever the app comes back to the screen it asks
  // /app-version. A newer build shows an Update sheet; Update refreshes the
  // app onto the new version (no reinstall). Later hides it for 30 minutes.
  (function () {
    var meta = document.querySelector('meta[name="oxy-build"]'), mine = meta && meta.content;
    var inApp = (window.matchMedia && matchMedia('(display-mode: standalone)').matches) || navigator.standalone === true;
    if (!mine || !(inApp || /[?&]pwa_update_test=1/.test(location.search))) return;
    var LATER = 'oxy_upd_later', shown = false;
    function snoozed() { try { return Date.now() - (+sessionStorage.getItem(LATER) || 0) < 30 * 60000; } catch (e) { return false; } }
    function sheetUpd() {
      if (shown || document.querySelector('.pwa-sheet')) return;
      shown = true;
      var s = document.createElement('div'); s.className = 'pwa-sheet pwa-upd'; s.setAttribute('role', 'dialog'); s.setAttribute('aria-label', 'Update available');
      s.innerHTML = '<div class="pwa-row"><img src="/static/app/icon-192.png" alt=""><div><b>Update available</b>' +
        '<span>A new version of Inventory Lifecycle is ready. Update now to get the latest changes.</span></div></div>' +
        '<div class="pwa-btns"><button type="button" class="pwa-later">Later</button><button type="button" class="pwa-go"><i class="bi bi-arrow-repeat me-1"></i>Update</button></div>';
      s.querySelector('.pwa-later').addEventListener('click', function () {
        try { sessionStorage.setItem(LATER, String(Date.now())); } catch (e) {}
        s.classList.remove('pwa-in'); setTimeout(function () { s.remove(); shown = false; }, 300);
      });
      s.querySelector('.pwa-go').addEventListener('click', function () {
        var b = this; b.disabled = true; b.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>Updating…';
        var go = function () { location.reload(); };
        if ('serviceWorker' in navigator) navigator.serviceWorker.getRegistration().then(function (r) { return r && r.update(); }).then(go, go);
        else go();
      });
      document.body.appendChild(s);
      requestAnimationFrame(function () { requestAnimationFrame(function () { s.classList.add('pwa-in'); }); });
    }
    function check() {
      if (document.hidden || snoozed() || shown) return;
      fetch('/app-version', { cache: 'no-store', credentials: 'same-origin' })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) { if (d && d.build && d.build !== mine) sheetUpd(); })
        .catch(function () {});
    }
    setInterval(check, 5 * 60000);
    document.addEventListener('visibilitychange', function () { if (!document.hidden) check(); });
    window.addEventListener('online', check);
    setTimeout(check, 4000);
    window.oxyUpdatePreview = sheetUpd;   // for screenshots / testing
  })();

  var KEY = 'oxy_pwa_later', DAYS = 14, IOS_DONE = 'oxy_pwa_ios_done';
  var standalone = (window.matchMedia && matchMedia('(display-mode: standalone)').matches) || navigator.standalone === true;
  var touch = window.matchMedia && matchMedia('(pointer: coarse)').matches;
  var ua = navigator.userAgent || '';
  var ios = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && 'ontouchend' in document);
  var iosSafari = ios && /Safari/.test(ua) && !/CriOS|FxiOS|EdgiOS|OPiOS|Instagram|FBAN|FBAV|Line\//.test(ua);
  function later() { try { var t = +localStorage.getItem(KEY); return t && Date.now() - t < DAYS * 864e5; } catch (e) { return false; } }
  function iosDone() { try { var t = +localStorage.getItem(IOS_DONE); return t && Date.now() - t < 180 * 864e5; } catch (e) { return false; } }
  if (standalone || !touch || later()) return;

  var deferred = null, sheet = null;
  function el(tag, cls, txt) { var e = document.createElement(tag); if (cls) e.className = cls; if (txt != null) e.textContent = txt; return e; }
  function hide(remember) {
    if (remember) { try { localStorage.setItem(KEY, String(Date.now())); } catch (e) {} }
    if (sheet) { sheet.classList.remove('pwa-in'); var s = sheet; setTimeout(function () { s.remove(); }, 300); sheet = null; }
  }
  function show(iosMode) {
    if (sheet) return;
    sheet = el('div', 'pwa-sheet'); sheet.setAttribute('role', 'dialog'); sheet.setAttribute('aria-label', 'Install Inventory Lifecycle');
    var row = el('div', 'pwa-row'), img = el('img'); img.src = '/static/app/icon-192.png'; img.alt = '';
    var tx = el('div'); tx.appendChild(el('b', null, 'Install Inventory Lifecycle'));
    tx.appendChild(el('span', null, 'Add the app to your home screen — opens full screen, one tap away.'));
    var x = el('button', 'pwa-x', '×'); x.type = 'button'; x.setAttribute('aria-label', 'Not now');
    x.addEventListener('click', function () { hide(true); });
    row.appendChild(img); row.appendChild(tx); row.appendChild(x); sheet.appendChild(row);
    var btns = el('div', 'pwa-btns'), no = el('button', null, 'Not now'); no.type = 'button';
    no.addEventListener('click', function () { hide(true); });
    if (iosMode) {
      var how = el('div', 'pwa-ios');
      how.innerHTML = 'Tap <i class="bi bi-box-arrow-up"></i> <b>Share</b> at the bottom of Safari, then <b>Add to Home Screen</b> <i class="bi bi-plus-square"></i>.';
      sheet.appendChild(how);
      var ok = el('button', 'pwa-go', 'Got it'); ok.type = 'button';
      ok.addEventListener('click', function () { try { localStorage.setItem(IOS_DONE, String(Date.now())); } catch (e) {} hide(false); });
      btns.appendChild(no); btns.appendChild(ok);
    } else {
      var go = el('button', 'pwa-go', 'Install'); go.type = 'button';
      go.addEventListener('click', function () {
        if (!deferred) { hide(false); return; }
        deferred.prompt();
        deferred.userChoice.then(function (c) { hide(c && c.outcome !== 'accepted'); }).catch(function () { hide(false); });
        deferred = null;
      });
      btns.appendChild(no); btns.appendChild(go);
    }
    sheet.appendChild(btns); document.body.appendChild(sheet);
    requestAnimationFrame(function () { requestAnimationFrame(function () { sheet && sheet.classList.add('pwa-in'); }); });
  }
  window.addEventListener('beforeinstallprompt', function (e) { e.preventDefault(); deferred = e; setTimeout(function () { show(false); }, 1200); });
  window.addEventListener('appinstalled', function () { hide(false); });
  if (iosSafari && !iosDone()) window.addEventListener('load', function () { setTimeout(function () { show(true); }, 1500); });
  window.oxyPwaPreview = show;   // for screenshots / testing
})();
