/* Installable Inventory Lifecycle app (2026-12-09, Pankaj): registers /sw.js and,
   on phones and tablets, offers "Install Inventory Lifecycle".
   Android / Chrome: the browser's install prompt behind our Install button.
   iPhone / iPad (Safari): no prompt exists, so we show how to Add to Home Screen.
   "Not now" hides it for 14 days on this device; iPhone "Got it" for 180 days
   (Safari can't tell whether the app is already on the home screen).
   Never shown inside the installed app, nor when Chrome reports it installed. */
(function () {
  // White-label (2026-12-13): app name and icons from the page (window.OXY_BRAND).
  var BR = window.OXY_BRAND || {}, escH = function (t) { return String(t).replace(/[&<>"']/g, function (c) { return '&#' + c.charCodeAt(0) + ';'; }); };
  var APP = BR.app || 'Inventory Lifecycle', APP_ICON = BR.app_icon || '/static/app/icon-192.png', TOUCH_ICON = BR.app_icon || '/static/app/apple-touch-icon.png';
  if ('serviceWorker' in navigator) {
    window.addEventListener('load', function () { navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(function () {}); });
  }
  // ── Refresh on return (2026-12-09, Pankaj) ──
  // In the installed app, coming back after 15 seconds or more in another app
  // reloads the page for the latest data, behind the Inventory Lifecycle
  // loading screen. Skipped while something is being typed or a pop-up is open,
  // so nothing unsaved is lost.
  (function () {
    var inApp = (window.matchMedia && matchMedia('(display-mode: standalone)').matches) || navigator.standalone === true;
    if (!inApp && !/[?&]pwa_resume_test=1/.test(location.search)) return;
    var hiddenAt = 0, dirty = false, AWAY_MS = /[?&]pwa_resume_test=1/.test(location.search) ? 0 : 15000;
    document.addEventListener('input', function (e) {
      if (e.target && e.target.closest && !e.target.closest('.gtable-search-input, input[type=search], #tbSearch')) dirty = true;
    }, true);
    document.addEventListener('submit', function () { dirty = false; }, true);
    window.oxyPwaSplash = function () {
      if (document.querySelector('.pwa-splash')) return;
      var d = document.createElement('div'); d.className = 'pwa-splash'; d.setAttribute('role', 'status');
      d.innerHTML = '<div class="bg"></div><div class="c"><span class="logo">' + (BR.icon ? '<img src="' + escH(BR.icon) + '" width="64" height="64" alt="" style="object-fit:contain">' : '<svg width="64" height="64" xmlns="http://www.w3.org/2000/svg" viewBox="7 7 50 50"> <!-- OxyPC box logo, C2 Round, no tile, full detail. Dark version: green box, white symbols. For dark backgrounds (Dark #212529, Navy, near-black). --> <defs><clipPath id="oxyBoxdark0"><path d="M28.06 11.17Q32 9 35.94 11.17L48.06 17.83Q52 20 52 24.50L52 39.50Q52 44 48.06 46.17L35.94 52.83Q32 55 28.06 52.83L15.94 46.17Q12 44 12 39.50L12 24.50Q12 20 15.94 17.83Z"/></clipPath></defs> <g clip-path="url(#oxyBoxdark0)"> <path d="M32 9l20 11v24L32 55 12 44V20z" fill="#129042"/> <path d="M12 20l20 11 20-11L32 9z" fill="#54BA48"/> <path d="M32 31v24l20-11V20z" fill="#0B6B30"/> <g transform="matrix(1 .55 0 1 0 0)"><g transform="translate(22 24) scale(.85) translate(-22 -24)"><rect x="15.5" y="18" width="13" height="9" rx="1" fill="none" stroke="#ffffff" stroke-width="2.2"/><path d="M14 30h16" stroke="#ffffff" stroke-width="2.6" stroke-linecap="round"/></g></g> <g transform="matrix(20 -11 0 24 32 31)"><g transform="translate(0.07 0.008) scale(0.92)"><path d="M.30 .24h.36q.04 0 .04 .04v.10h.10l.10 .14v.20q0 .03-.03 .03H.30q-.03 0-.03-.03V.27q0-.03 .03-.03z" fill="#ffffff"/><path d="M.73 .42h.06l.07 .10h-.13z" fill="#0B6B30"/><circle cx=".40" cy=".70" r=".12" fill="#0B6B30"/><circle cx=".40" cy=".70" r=".085" fill="#ffffff"/><circle cx=".79" cy=".70" r=".12" fill="#0B6B30"/><circle cx=".79" cy=".70" r=".085" fill="#ffffff"/><path d="M.14 .36h.12M.06 .48h.20" stroke="#ffffff" stroke-width=".055" stroke-linecap="round"/></g></g> <path d="M25 21.4L29.5 23.88L39 18.65" fill="none" stroke="#0B6B30" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/> <path d="M25 20L29.5 22.48L39 17.25" fill="none" stroke="#ffffff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/> </g> </svg>') + '</span>' +
        '<h1>' + escH(APP) + '</h1><div class="bar"><span></span></div><p>Loading\u2026</p></div>';
      document.body.appendChild(d);
    };
    document.addEventListener('visibilitychange', function () {
      if (document.hidden) { hiddenAt = Date.now(); return; }
      if (!hiddenAt || Date.now() - hiddenAt < AWAY_MS) return;
      hiddenAt = 0;
      if (dirty || document.querySelector('.modal.show, .fi-wrap, .oxa.oxa-open')) return;
      window.oxyPwaSplash();
      setTimeout(function () { location.reload(); }, 50);
    });
  })();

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
      s.innerHTML = '<div class="pwa-row"><img src="' + escH(APP_ICON) + '" alt=""><div><b>Update available</b>' +
        '<span>A new version of ' + escH(APP) + ' is ready. Update now to get the latest changes.</span></div></div>' +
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

    // "Updated to the latest version" (2026-12-09, Pankaj): the app refreshes
    // itself on launch and when you come back to it, so a new release usually
    // arrives without the Update sheet. When the build changed since the last
    // time this app was open, a short message says so.
    var SEEN = 'oxy_build_seen', prev = null;
    try { prev = localStorage.getItem(SEEN); localStorage.setItem(SEEN, mine); } catch (e) {}
    function toast(html, ms) {
      var t = document.createElement('div'); t.className = 'pwa-toast'; t.setAttribute('role', 'status'); t.innerHTML = html;
      document.body.appendChild(t);
      requestAnimationFrame(function () { requestAnimationFrame(function () { t.classList.add('pwa-in'); }); });
      setTimeout(function () { t.classList.remove('pwa-in'); setTimeout(function () { t.remove(); }, 400); }, ms || 3500);
    }
    if (prev && prev !== mine) setTimeout(function () {
      toast('<i class="bi bi-check-circle-fill"></i><span>Updated to the latest version</span>');
    }, 700);
    window.oxyUpdatedPreview = function () { toast('<i class="bi bi-check-circle-fill"></i><span>Updated to the latest version</span>'); };

    // New app icon on iPhone / iPad (2026-12-09): iOS keeps the icon from when
    // the app was added, so after an icon change it tells the user once how to
    // get it. Bump ICON_VER whenever static/app/apple-touch-icon.png changes.
    var ICON_VER = '2026-12-09', ICON_KEY = 'oxy_icon_seen';
    var isIOS = /iPhone|iPad|iPod/.test(navigator.userAgent || '') || (/Macintosh/.test(navigator.userAgent || '') && 'ontouchend' in document);
    var iconSeen = null; try { iconSeen = localStorage.getItem(ICON_KEY); } catch (e) {}
    if (isIOS && (inApp || /[?&]pwa_update_test=1/.test(location.search)) && iconSeen !== ICON_VER) setTimeout(function iconNote() {
      // wait while a pop-up (e.g. attendance) or another sheet is open
      if (document.querySelector('.pwa-sheet, .modal.show')) return setTimeout(iconNote, 4000);
      var s = document.createElement('div'); s.className = 'pwa-sheet pwa-upd'; s.setAttribute('role', 'dialog'); s.setAttribute('aria-label', 'New app icon');
      s.innerHTML = '<div class="pwa-row"><img src="' + escH(TOUCH_ICON) + '" alt=""><div><b>New app icon</b>' +
        '<span>iPhone keeps the old icon until the app is added again. To get the new one: press and hold the app on your Home Screen \u2192 Remove App, then open this site in Safari \u2192 Share \u2192 Add to Home Screen. Skip this if the icon already looks like this one.</span></div></div>' +
        '<div class="pwa-btns"><button type="button" class="pwa-go">Got it</button></div>';
      s.querySelector('.pwa-go').addEventListener('click', function () {
        try { localStorage.setItem(ICON_KEY, ICON_VER); } catch (e) {}
        s.classList.remove('pwa-in'); setTimeout(function () { s.remove(); }, 300);
      });
      document.body.appendChild(s);
      requestAnimationFrame(function () { requestAnimationFrame(function () { s.classList.add('pwa-in'); }); });
    }, 2500);
  })();

  var KEY = 'oxy_pwa_later', DAYS = 14, IOS_DONE = 'oxy_pwa_ios_done';
  var standalone = (window.matchMedia && matchMedia('(display-mode: standalone)').matches) || navigator.standalone === true;
  var touch = window.matchMedia && matchMedia('(pointer: coarse)').matches;
  var ua = navigator.userAgent || '';
  var ios = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && 'ontouchend' in document);
  // Safari, and Chrome / Edge on iOS 16.4+ (they also offer Add to Home Screen); in-app
  // browsers (Instagram, Facebook...) get a "open in Safari" hint.
  var iosSafari = ios;
  function later() { try { var t = +localStorage.getItem(KEY); return t && Date.now() - t < DAYS * 864e5; } catch (e) { return false; } }
  function iosDone() { try { var t = +localStorage.getItem(IOS_DONE); return t && Date.now() - t < 180 * 864e5; } catch (e) { return false; } }
  // iPhone app installed (2026-12-13): the Home Screen app tells the server once
  // a month (it has its own storage, separate from Safari) ...
  var csrf = (document.cookie.match(/(?:^|; )csrf_token=([^;]*)/) || [])[1];
  if (standalone && ios && csrf) {
    var MARK = 'oxy_pwa_marked', mt = 0; try { mt = +localStorage.getItem(MARK); } catch (e) {}
    if (!mt || Date.now() - mt > 30 * 864e5) {
      fetch('/app-installed', { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRF-Token': decodeURIComponent(csrf) } })
        .then(function (r) { if (r.ok) { try { localStorage.setItem(MARK, String(Date.now())); } catch (e) {} } }).catch(function () {});
    }
  }
  if (standalone || !touch || later()) return;

  var deferred = null, sheet = null;
  function el(tag, cls, txt) { var e = document.createElement(tag); if (cls) e.className = cls; if (txt != null) e.textContent = txt; return e; }
  function hide(remember) {
    if (remember) { try { localStorage.setItem(KEY, String(Date.now())); } catch (e) {} }
    if (sheet) { if (sheet._arrow) sheet._arrow.remove(); sheet.classList.remove('pwa-in'); var s = sheet; setTimeout(function () { s.remove(); }, 300); sheet = null; }
  }
  function show(iosMode) {
    if (sheet) return;
    sheet = el('div', 'pwa-sheet'); sheet.setAttribute('role', 'dialog'); sheet.setAttribute('aria-label', 'Install ' + APP);
    var row = el('div', 'pwa-row'), img = el('img'); img.src = APP_ICON; img.alt = '';
    var tx = el('div'); tx.appendChild(el('b', null, 'Install ' + APP));
    tx.appendChild(el('span', null, 'Add the app to your home screen — opens full screen, one tap away.'));
    var x = el('button', 'pwa-x', '×'); x.type = 'button'; x.setAttribute('aria-label', 'Not now');
    x.addEventListener('click', function () { hide(true); });
    row.appendChild(img); row.appendChild(tx); row.appendChild(x); sheet.appendChild(row);
    var btns = el('div', 'pwa-btns'), no = el('button', null, 'Not now'); no.type = 'button';
    no.addEventListener('click', function () { hide(true); });
    if (iosMode) {
      // iPhone / iPad (2026-12-10, Pankaj): the same Install button as Android. iOS
      // lets no website install itself, so Install opens the two Safari steps
      // (Share -> Add to Home Screen) with an arrow at the Share button.
      var go2 = el('button', 'pwa-go', 'Install'); go2.type = 'button';
      go2.addEventListener('click', function () {
        if (sheet.querySelector('.pwa-ios')) return;
        var inAppBrowser = /Instagram|FBAN|FBAV|Line\//.test(ua);
        var shareTop = /CriOS|EdgiOS/.test(ua) || /iPad/.test(ua) || (/Macintosh/.test(ua) && 'ontouchend' in document);
        var how = el('div', 'pwa-ios');
        how.innerHTML = inAppBrowser
          ? 'Open this page in <b>Safari</b> first (menu <b>⋯</b> → Open in browser), then tap Install again.'
          : '<ol class="pwa-steps"><li>Tap <i class="bi bi-box-arrow-up"></i> <b>Share</b> ' + (shareTop ? 'at the top right' : 'at the bottom of the screen') + '</li>' +
            '<li>Scroll down, tap <b>Add to Home Screen</b> <i class="bi bi-plus-square"></i></li>' +
            '<li>Tap <b>Add</b> — the app appears on your Home Screen</li></ol>';
        sheet.insertBefore(how, btns);
        if (!inAppBrowser) {
          var ar = el('div', 'pwa-arrow' + (shareTop ? ' pwa-arrow-top' : ''));
          ar.innerHTML = '<i class="bi bi-arrow-' + (shareTop ? 'up' : 'down') + '"></i>';
          document.body.appendChild(ar); sheet._arrow = ar;
          if (!shareTop) sheet.classList.add('pwa-lift');   // room for the arrow under the sheet
        }
        go2.textContent = 'Done';
        go2.onclick = function () { try { localStorage.setItem(IOS_DONE, String(Date.now())); } catch (e) {} hide(false); };
      });
      btns.appendChild(no); btns.appendChild(go2);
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
  // ... and Safari asks first: no Install prompt for someone who already has the app.
  if (iosSafari && !iosDone()) window.addEventListener('load', function () {
    var ask = csrf ? fetch('/app-installed', { credentials: 'same-origin', headers: { 'Accept': 'application/json' } })
      .then(function (r) { return r.ok ? r.json() : {}; }).catch(function () { return {}; }) : Promise.resolve({});
    ask.then(function (d) { if (!(d && d.installed)) setTimeout(function () { show(true); }, 1500); });
  });
  window.oxyPwaPreview = show;   // for screenshots / testing
})();
