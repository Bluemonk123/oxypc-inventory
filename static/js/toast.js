/* Global toast messages (2026-10-31) — loaded on every page by base.html.
 *
 * window.showTopToast(type, message, title)
 *   success → a toast top centre (#centerToastContainer, made on first use;
 *   2026-11-16). Other types → the top-right stack (#notifToastContainer,
 *   shared with the live notification pop-ups). type = success | danger | warning | primary.
 *   Text only (no HTML). Closes itself after 6 s; ✕ closes it sooner.
 *   Pages call it for actions that don't reload the page.
 *
 * window.flashAsToast()
 *   Turns the page's green ?success= banner into that toast. Runs on EVERY
 *   page automatically (DOMContentLoaded) — the text is the page's own result
 *   message, unchanged; only where it shows moves. Also removes a page's own
 *   copy of the same banner (several pages printed one too, so it showed
 *   twice) and drops ?success= from the address bar so a refresh doesn't
 *   repeat it. Errors and warnings stay as banners.
 */
(function () {
  function norm(s) { return String(s == null ? '' : s).replace(/\+/g, ' ').replace(/\s+/g, ' ').trim(); }

  // Success messages sit top centre (2026-11-16, Pankaj), in their own stack;
  // other types and the live notification pop-ups stay top-right.
  function centreBox() {
    var c = document.getElementById('centerToastContainer');
    if (!c && document.body) {
      c = document.createElement('div');
      c.id = 'centerToastContainer';
      c.className = 'toast-container position-fixed top-0 start-50 translate-middle-x p-3';
      c.style.zIndex = '1095';
      c.setAttribute('aria-live', 'polite');
      document.body.appendChild(c);
    }
    return c;
  }

  window.showTopToast = function (type, message, title) {
    var box = type === 'success' ? centreBox() : document.getElementById('notifToastContainer');
    if (!box || !message) return;
    var el = document.createElement('div');
    el.className = 'toast align-items-center text-bg-' + (type || 'primary') + ' border-0 show shadow mb-2 oxy-t';   // oxy-t: motion.css (2026-12-13)
    el.setAttribute('role', 'alert');
    var wrap = document.createElement('div'); wrap.className = 'd-flex';
    var body = document.createElement('div'); body.className = 'toast-body';
    if (title) { var t = document.createElement('div'); t.className = 'fw-semibold small'; t.textContent = title; body.appendChild(t); }
    var m = document.createElement('div'); m.className = 'small';
    var ic = document.createElement('i');
    ic.className = 'bi ' + ({ success: 'bi-check-circle', danger: 'bi-exclamation-circle', warning: 'bi-exclamation-triangle' }[type] || 'bi-info-circle') + ' me-2';
    m.appendChild(ic); m.appendChild(document.createTextNode(message)); body.appendChild(m);
    var btn = document.createElement('button');
    btn.type = 'button'; btn.className = 'btn-close btn-close-white me-2 m-auto'; btn.setAttribute('aria-label', 'Close');
    // Micro-interactions (2026-12-13): springs in, a timer bar runs down,
    // slides out (motion.css). Hovering pauses the bar, not the timer.
    var life = /^Copied: /.test(message) ? 2500 : 6000;
    function close() { if (!el.parentNode || el._out) return; el._out = 1; el.classList.add('oxy-t-out'); setTimeout(function () { el.remove(); }, 260); }
    btn.addEventListener('click', close);
    wrap.appendChild(body); wrap.appendChild(btn); el.appendChild(wrap);
    var tbar = document.createElement('div'); tbar.className = 'oxy-tbar'; tbar.style.animationDuration = life + 'ms'; el.appendChild(tbar);
    box.appendChild(el);
    setTimeout(close, life);
    if (type === 'success' && window.oxyMotion && life === 6000) {
      window.oxyMotion._lastSuccess = message;                      // item 4: the saved record's row flashes
      document.querySelectorAll('.oxy-busy').forEach(function (b) { window.oxyMotion.done(b); });   // item 6: tick
    }
  };

  var done = false;
  window.flashAsToast = function () {
    if (done) return;
    var flash = document.getElementById('flashMessages');
    var param = null;
    try { param = new URLSearchParams(location.search).get('success'); } catch (e) {}
    var shown = false;
    if (flash) {
      flash.querySelectorAll('.alert-success').forEach(function (a) {
        var text = norm(a.textContent);
        a.remove();
        if (text) { window.showTopToast('success', text); shown = true; }
      });
    }
    if (param) {
      var p = norm(param);
      // A page's own copy of the same message.
      document.querySelectorAll('.alert-success').forEach(function (a) {
        if (norm(a.textContent) === p) a.remove();
      });
      if (!shown && p) { window.showTopToast('success', p); }
      try {
        var u = new URL(location.href); u.searchParams.delete('success');
        history.replaceState(history.state, '', u.pathname + (u.searchParams.toString() ? '?' + u.searchParams : '') + u.hash);
      } catch (e) {}
    }
    done = true;
  };

  document.addEventListener('DOMContentLoaded', function () { window.flashAsToast(); });
})();
