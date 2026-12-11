/* Overdue & Pending alarm (2026-12-11, Pankaj): the alarm clock after the bell.
   Shown (and pulsing) when GET /reminders/summary has anything for this user;
   click opens #remPanel with one line per kind, each a link to its page.
   Refreshes every 5 minutes. Text is inserted as text, never as HTML. */
(function start() {
  if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', start); return; }
  var wrap = document.getElementById('remWrap'), btn = document.getElementById('remBtn');
  var panel = document.getElementById('remPanel'), body = document.getElementById('remPanelBody');
  var back = document.getElementById('remPanelBackdrop');
  if (!wrap || !btn || !panel) return;
  var data = { items: [], total: 0 };
  function el(tag, cls, txt) { var e = document.createElement(tag); if (cls) e.className = cls; if (txt != null) e.textContent = txt; return e; }

  function paint() {
    var n = data.total || 0;
    wrap.classList.toggle('d-none', !n);
    btn.classList.toggle('rem-pulse', n > 0);
    var b = document.getElementById('remBadge');
    if (b) b.textContent = n > 99 ? '99+' : String(n);
    var c = document.getElementById('remPanelCount');
    if (c) c.textContent = n ? String(n) : '';
    body.textContent = '';
    if (!data.items.length) { body.appendChild(el('div', 'np-empty', 'Nothing overdue or pending.')); return; }
    data.items.forEach(function (it) {
      var a = el('a', 'rem-item'); a.href = it.url;
      var ic = el('span', 'rem-ic t-' + it.tone); ic.appendChild(el('i', 'bi ' + it.icon)); a.appendChild(ic);
      var tx = el('span', 'rem-txt'); tx.appendChild(el('span', 'rem-label', it.label));
      if (it.hint) tx.appendChild(el('span', 'rem-hint', it.hint));
      a.appendChild(tx);
      a.appendChild(el('span', 'rem-n t-' + it.tone, String(it.count)));
      a.appendChild(el('i', 'bi bi-chevron-right'));
      body.appendChild(a);
    });
  }
  function load(fresh) {
    return fetch('/reminders/summary' + (fresh ? '?fresh=1' : ''), { credentials: 'same-origin' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d && d.items) { data = d; paint(); } })
      .catch(function () {});
  }
  function place() {
    var z = parseFloat(getComputedStyle(document.body).zoom) || 1;
    var vw = window.innerWidth / z, w = Math.min(380, vw - 16);
    var r = btn.getBoundingClientRect(), cx = (r.left + r.width / 2) / z;
    var left = Math.max(8, Math.min(vw - w - 8, cx - w + 28));
    panel.style.top = (r.bottom / z + 10) + 'px'; panel.style.left = left + 'px';
    var ar = panel.querySelector('.np-arrow');
    ar.style.left = Math.max(12, Math.min(w - 24, cx - left - 6)) + 'px';
  }
  function open() {
    if (typeof window.closeNotifPanel === 'function') window.closeNotifPanel();
    place(); panel.classList.add('np-open'); panel.removeAttribute('aria-hidden'); back.classList.remove('d-none');
    load(true);
  }
  function close() { panel.classList.remove('np-open'); panel.setAttribute('aria-hidden', 'true'); back.classList.add('d-none'); }
  btn.addEventListener('click', function () { panel.classList.contains('np-open') ? close() : open(); });
  back.addEventListener('click', close);
  document.getElementById('remClose').addEventListener('click', close);
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && panel.classList.contains('np-open')) close(); });
  window.addEventListener('resize', function () { if (panel.classList.contains('np-open')) place(); });
  load(false);
  setInterval(function () { if (!document.hidden) load(false); }, 5 * 60 * 1000);
})();
