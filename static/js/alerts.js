/* Alerts dropdown under the bell + "Alerts Full View" modal (2026-12-08, Pankaj).
   openNotifPanel / closeNotifPanel keep their names (bell uses data-on-click).
   Any element with data-alert='{json}' opens the full view (also used on
   /notifications/alerts). Text is always inserted as text, never as HTML. */
(function () {
  var TYPE = { alert: ['t-alert', 'bi-exclamation-octagon', 'Alert', 'danger'], warning: ['t-warning', 'bi-exclamation-triangle', 'Warning', 'warning'],
               success: ['t-success', 'bi-check2-circle', 'Success', 'success'], info: ['t-info', 'bi-info-circle', 'Info', 'info'] };
  function typ(t) { return TYPE[t] || TYPE.info; }
  function el(tag, cls, txt) { var e = document.createElement(tag); if (cls) e.className = cls; if (txt != null) e.textContent = txt; return e; }
  function ago(iso) {
    if (!iso) return '';
    var s = (Date.now() - new Date(iso).getTime()) / 1000;
    if (!(s >= 0)) return '';
    if (s < 60) return 'now';
    if (s < 3600) return Math.floor(s / 60) + 'm';
    if (s < 86400) return Math.floor(s / 3600) + 'h';
    if (s < 86400 * 7) return Math.floor(s / 86400) + 'd';
    return new Date(iso).toLocaleDateString('en-IN', { day: '2-digit', month: 'short' });
  }

  // ── full view modal ──
  var modal = null;
  function ensureModal() {
    if (modal) return modal;
    var m = el('div', 'modal fade'); m.id = 'alertFullView'; m.tabIndex = -1; m.setAttribute('aria-labelledby', 'afvTitle');
    m.innerHTML = '<div class="modal-dialog modal-dialog-centered modal-dialog-scrollable"><div class="modal-content">' +
      '<div class="modal-header gap-2"><span class="np-ic afv-ic"><i class="bi"></i></span><div class="flex-grow-1 min-w-0">' +
      '<div class="small text-muted">Alerts Full View</div><h5 class="modal-title fs-6 fw-semibold mb-0" id="afvTitle"></h5></div>' +
      '<button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button></div>' +
      '<div class="modal-body"><div class="afv-msg mb-3"></div><dl></dl></div>' +
      '<div class="modal-footer"><a class="btn btn-sm btn-outline-primary afv-dev d-none" href="#"><i class="bi bi-upc-scan me-1"></i>Open device</a>' +
      '<button type="button" class="btn btn-sm btn-outline-primary afv-tkt d-none"><i class="bi bi-chat-left-text me-1"></i>Open ticket / Reply</button>' +
      '<a class="btn btn-sm btn-outline-secondary" href="/notifications/alerts">All alerts</a>' +
      '<button type="button" class="btn btn-sm btn-primary" data-bs-dismiss="modal">Close</button></div></div></div>';
    document.body.appendChild(m); modal = m; return m;
  }
  function openFull(n) {
    var m = ensureModal(), t = typ(n.notification_type);
    var ic = m.querySelector('.afv-ic'); ic.className = 'np-ic afv-ic ' + t[0]; ic.querySelector('i').className = 'bi ' + t[1];
    m.querySelector('#afvTitle').textContent = n.title || '';
    m.querySelector('.afv-msg').textContent = n.message || '';
    var dl = m.querySelector('dl'); dl.textContent = '';
    function row(k, v) { if (!v) return; dl.appendChild(el('dt', null, k)); dl.appendChild(el('dd', null, v)); }
    row('Type', t[2]); row('Date / Time', n.created_at); row('Tag', n.barcode);
    row('Brand / Model', [n.brand, n.model].filter(Boolean).join(' ')); row('Stage', n.stage);
    var dev = m.querySelector('.afv-dev');
    if (n.barcode) { dev.href = '/devices/' + encodeURIComponent(n.barcode); dev.classList.remove('d-none'); } else dev.classList.add('d-none');
    // Ticket alerts (2026-12-13, Pankaj): open the ticket's conversation to read and reply.
    var tk = m.querySelector('.afv-tkt'), tm = /ticket\s+#?(\d{6,})/i.exec((n.title || '') + ' ' + (n.message || ''));
    if (tm && window.openTicketThread) { tk.dataset.ticket = tm[1]; tk.classList.remove('d-none'); } else tk.classList.add('d-none');
    if (window.bootstrap) bootstrap.Modal.getOrCreateInstance(m).show();
  }
  window.oxyAlertView = openFull;
  document.addEventListener('click', function (e) {
    var b = e.target.closest('.afv-tkt');
    if (!b || !b.dataset.ticket || !window.openTicketThread) return;
    var id = b.dataset.ticket, m = document.getElementById('alertFullView');
    if (m && window.bootstrap) bootstrap.Modal.getOrCreateInstance(m).hide();
    setTimeout(function () { window.openTicketThread('/tickets/' + encodeURIComponent(id) + '/thread', id); }, 250);
  });
  document.addEventListener('click', function (e) {
    var t = e.target.closest('[data-alert]');
    if (!t || e.target.closest('a[href]')) return;
    try { openFull(JSON.parse(t.getAttribute('data-alert'))); } catch (x) {}
  });
  document.addEventListener('keydown', function (e) {
    if ((e.key === 'Enter' || e.key === ' ') && e.target.matches && e.target.matches('[data-alert][tabindex]')) { e.preventDefault(); e.target.click(); }
  });

  // ── dropdown under the bell ──
  function bell() {
    var bs = document.querySelectorAll('[data-on-click="openNotifPanel"]');
    for (var i = 0; i < bs.length; i++) if (bs[i].offsetParent) return bs[i];
    return null;
  }
  function place(p) {
    var b = bell(), z = parseFloat(getComputedStyle(document.body).zoom) || 1;
    var vw = window.innerWidth / z, w = Math.min(380, vw - 16);
    var arrow = p.querySelector('.np-arrow');
    if (!b) { p.style.top = '60px'; p.style.left = (vw - w - 8) + 'px'; arrow.style.display = 'none'; return; }
    var r = b.getBoundingClientRect(), cx = (r.left + r.width / 2) / z;
    var left = Math.max(8, Math.min(vw - w - 8, cx - w + 28));
    p.style.top = (r.bottom / z + 10) + 'px'; p.style.left = left + 'px';
    arrow.style.display = ''; arrow.style.left = Math.max(12, Math.min(w - 24, cx - left - 6)) + 'px';
  }
  var openAlertKeys = {};   // the card opened while the panel is open
  window.openNotifPanel = function () {
    var p = document.getElementById('notifPanel'), body = document.getElementById('notifPanelBody'), cnt = document.getElementById('notifPanelCount');
    if (!p) return;
    place(p); p.classList.add('np-open'); p.removeAttribute('aria-hidden');
    document.getElementById('notifPanelBackdrop').classList.remove('d-none');
    body.innerHTML = '<div class="np-empty"><span class="spinner-border spinner-border-sm"></span> Loading…</div>';
    fetch('/notifications/recent', { credentials: 'same-origin' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        ['notifBadge', 'sidebarNotifBadge'].forEach(function (id) { var x = document.getElementById(id); if (x) x.classList.add('d-none'); });
        var list = d.notifications || [];
        if (cnt) cnt.textContent = list.length ? String(list.length) : '';
        body.textContent = '';
        if (!list.length) { body.appendChild(el('div', 'np-empty', 'No alerts in the last 30 days.')); return; }
        // One card per subject (2026-12-14, Pankaj) - "Tag picked by another engineer - Vishal",
        // "Large export by surya", "New Ticket 10000054" -> one card each for all of their kind,
        // the same card as the Overdue panel (stack-list.js oxyGroupCard); a tap opens the alerts.
        var order = [], groups = {};
        list.forEach(function (n) {
          var subj = (n.title || '').split(/\s+[\u2014\u2013-]\s+/)[0]
            .replace(/\s+by\s+\S+$/i, '').replace(/[\s:#-]+\S*\d\S*$/, '').trim() || 'Other';
          var k = subj.toLowerCase();
          if (!groups[k]) { groups[k] = { label: subj, items: [] }; order.push(k); }
          groups[k].items.push(n);
        });
        var TONE = { alert: 'danger', warning: 'warning', success: 'success', info: 'info' };
        order.forEach(function (k) {
          var g = groups[k], first = g.items[0], t = typ(first.notification_type);
          var rest = (first.title || '').slice(g.label.length).replace(/^[\s\u2014\u2013:-]+/, '').replace(/^by\s+/i, '').trim();
          body.appendChild(window.oxyGroupCard({
            key: k, label: g.label, count: g.items.length, tone: TONE[first.notification_type] || 'info', icon: t[1],
            hint: (g.items.length > 1 ? 'Latest: ' : '') + (rest || first.message || '') + ' \u00b7 ' + ago(first.ts),
            state: openAlertKeys,
            rows: g.items.map(function (n) {
              return { title: n.title || '', sub: (n.barcode ? n.barcode + ' \u00b7 ' : '') + (n.message || ''), right: ago(n.ts),
                       attrs: { 'data-alert': JSON.stringify(n), title: 'Open full message' } };
            })
          }));
        });
      })
      .catch(function () { body.textContent = ''; body.appendChild(el('div', 'np-empty text-danger', 'Could not load alerts.')); });
  };
  window.closeNotifPanel = function () {
    var p = document.getElementById('notifPanel'); if (!p) return;
    p.classList.remove('np-open'); p.setAttribute('aria-hidden', 'true');
    openAlertKeys = {};
    document.getElementById('notifPanelBackdrop').classList.add('d-none');
  };
  document.addEventListener('click', function (e) {   // opening the full view closes the dropdown
    if (e.target.closest('#notifPanel .np-item, #notifPanel .rgrp-row')) window.closeNotifPanel();
  });
  document.addEventListener('keydown', function (e) {
    var p = document.getElementById('notifPanel');
    if (e.key === 'Escape' && p && p.classList.contains('np-open')) window.closeNotifPanel();
  });
  window.addEventListener('resize', function () { var p = document.getElementById('notifPanel'); if (p && p.classList.contains('np-open')) place(p); });
})();
