/* Date reminders (2026-12-08, Pankaj) — routers/date_reminders.py.
 *
 * Expected Close / Delivery dates on Supplier Deals, Customer Deals, Purchase
 * Orders, Quotations and Sales Orders: a toast 24 hours before (the date is due
 * at 11:59 PM), at 12 hours, then every hour in the last 12 hours. Each reminder
 * (record + date + slot) shows once. Clicking a toast opens the Extend pop-up:
 * brief details of the record and a date field that takes future dates only.
 *
 * window.openDateExtend(kind, id) opens the same pop-up from any page (e.g. the
 * Sales Order page's Expected Delivery Date). After a save it fires
 * "oxy:date-extended" on document with {kind, id, date, date_text}.
 */
(function () {
  var user = (document.body && document.body.getAttribute('data-username')) || 'anon';
  if (user === 'anon') return;
  var POLL_MS = 5 * 60 * 1000;
  var seenMem = {};

  function esc(t) { var d = document.createElement('div'); d.textContent = t == null ? '' : String(t); return d.innerHTML; }
  function csrf() {
    var c = document.cookie.split('; ').find(function (x) { return x.indexOf('csrf_token=') === 0; });
    return c ? c.split('=')[1] : '';
  }
  function key(it) { return 'dr|' + user + '|' + it.kind + '|' + it.id + '|' + it.date + '|' + it.slot; }
  function seen(k) {
    if (seenMem[k]) return true;
    try { return !!localStorage.getItem(k); } catch (e) { return false; }
  }
  function markSeen(k) {
    seenMem[k] = 1;
    try { localStorage.setItem(k, String(Date.now())); } catch (e) { /* private window: memory only */ }
  }

  // ── Toasts ───────────────────────────────────────────────
  function stack() {
    var s = document.getElementById('drStack');
    if (!s) {
      s = document.createElement('div');
      s.id = 'drStack';
      s.className = 'dr-stack';
      s.setAttribute('aria-live', 'polite');
      document.body.appendChild(s);
    }
    return s;
  }
  function showToast(it) {
    var t = document.createElement('div');
    t.className = 'dr-toast' + (it.slot !== '24' && +it.slot <= 3 ? ' dr-urgent' : '');
    t.setAttribute('role', 'button');
    t.tabIndex = 0;
    t.setAttribute('data-kind', it.kind);
    t.setAttribute('data-id', it.id);
    t.innerHTML =
      '<div class="dr-ico"><i class="bi bi-alarm"></i></div>' +
      '<div class="dr-body">' +
        '<div class="dr-title">' + esc(it.date_label) + ' in ' + esc(it.left_text) + '</div>' +
        '<div class="dr-line"><span class="dr-kind">' + esc(it.label) + '</span> ' + esc(it.number) +
          (it.party ? ' · ' + esc(it.party) : '') + '</div>' +
        '<div class="dr-sub">Due ' + esc(it.date_text) + (it.can_extend ? ' · Click to extend' : ' · Click for details') + '</div>' +
      '</div>' +
      '<button type="button" class="btn-close btn-close-sm dr-x" aria-label="Dismiss"></button>';
    t.querySelector('.dr-x').addEventListener('click', function (e) { e.stopPropagation(); t.remove(); });
    var open = function () { window.openDateExtend(it.kind, it.id); };
    t.addEventListener('click', open);
    t.addEventListener('keydown', function (e) { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); } });
    // one toast per record: a newer slot replaces the older one
    Array.prototype.forEach.call(stack().querySelectorAll('.dr-toast'), function (o) {
      if (o.getAttribute('data-kind') === it.kind && o.getAttribute('data-id') === it.id) o.remove();
    });
    stack().appendChild(t);
  }

  function poll() {
    if (document.hidden) return;
    fetch('/date-reminders/due', { credentials: 'same-origin', headers: { 'Accept': 'application/json' } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d || !d.items) return;
        d.items.forEach(function (it) {
          var k = key(it);
          if (seen(k)) return;
          markSeen(k);
          showToast(it);
        });
      })
      .catch(function () { /* offline / logged out: try again next time */ });
  }

  // ── Extend pop-up ────────────────────────────────────────
  function modalEl() {
    var m = document.getElementById('drModal');
    if (m) return m;
    m = document.createElement('div');
    m.className = 'modal fade';
    m.id = 'drModal';
    m.tabIndex = -1;
    m.innerHTML =
      '<div class="modal-dialog modal-dialog-centered"><div class="modal-content">' +
        '<div class="modal-header py-2"><h6 class="modal-title"><i class="bi bi-calendar-plus me-2"></i><span id="drTitle">Extend Date</span></h6>' +
          '<button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button></div>' +
        '<form id="drForm" novalidate><div class="modal-body">' +
          '<div id="drDetails" class="small mb-3"></div>' +
          '<div id="drEdit">' +
            '<label for="drDate" class="form-label fw-semibold small mb-1" id="drDateLabel">New date</label>' +
            '<input type="date" id="drDate" class="form-control form-control-sm" required>' +
            '<div class="form-text">Future dates only.</div>' +
          '</div>' +
          '<div id="drErr" class="text-danger small mt-2 d-none"></div>' +
        '</div><div class="modal-footer py-2">' +
          '<a id="drOpen" class="btn btn-sm btn-outline-secondary me-auto" href="#"><i class="bi bi-box-arrow-up-right me-1"></i>Open</a>' +
          '<button type="button" class="btn btn-sm btn-outline-secondary" data-bs-dismiss="modal">Close</button>' +
          '<button type="submit" class="btn btn-sm btn-primary" id="drSave"><i class="bi bi-check2 me-1"></i>Save</button>' +
        '</div></form>' +
      '</div></div>';
    document.body.appendChild(m);
    m.querySelector('#drForm').addEventListener('submit', save);
    return m;
  }
  function tomorrow(iso) {
    var p = (iso || '').split('-'), d = p.length === 3 ? new Date(+p[0], +p[1] - 1, +p[2]) : new Date();
    d.setDate(d.getDate() + 1);
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
  }
  var current = null;
  window.openDateExtend = function (kind, id) {
    var m = modalEl();
    current = { kind: kind, id: id };
    m.querySelector('#drDetails').innerHTML = '<div class="text-muted"><span class="spinner-border spinner-border-sm me-2"></span>Loading…</div>';
    m.querySelector('#drErr').classList.add('d-none');
    bootstrap.Modal.getOrCreateInstance(m).show();
    fetch('/date-reminders/item?kind=' + encodeURIComponent(kind) + '&id=' + encodeURIComponent(id), { credentials: 'same-origin' })
      .then(function (r) { return r.json(); })
      .then(function (it) {
        if (it.error) { m.querySelector('#drDetails').innerHTML = '<div class="text-danger">' + esc(it.error) + '</div>'; return; }
        m.querySelector('#drTitle').textContent = 'Extend ' + it.date_label;
        var row = function (l, v) { return v ? '<tr><th class="text-muted fw-normal pe-3 text-nowrap">' + esc(l) + '</th><td class="fw-semibold">' + esc(v) + '</td></tr>' : ''; };
        m.querySelector('#drDetails').innerHTML =
          '<table class="table table-sm table-borderless mb-0 dr-details">' +
          row(it.label, it.number) + row('Title', it.title) + row('Account', it.party) + row('Status', it.status) +
          row('Owner', it.owner) + row(it.date_label, it.date_text) + '</table>';
        m.querySelector('#drDateLabel').textContent = 'New ' + it.date_label;
        var inp = m.querySelector('#drDate');
        inp.min = tomorrow(it.min_date);
        inp.value = it.date && it.date >= inp.min ? it.date : inp.min;
        m.querySelector('#drOpen').href = it.link;
        m.querySelector('#drEdit').classList.toggle('d-none', !it.can_extend);
        m.querySelector('#drSave').classList.toggle('d-none', !it.can_extend);
        if (!it.can_extend) {
          var e = m.querySelector('#drErr');
          e.textContent = "You don't have Edit permission for this record."; e.classList.remove('d-none');
        }
      })
      .catch(function () { m.querySelector('#drDetails').innerHTML = '<div class="text-danger">Could not load the record. Try again.</div>'; });
  };
  function save(e) {
    e.preventDefault();
    if (!current) return;
    var m = modalEl(), inp = m.querySelector('#drDate'), err = m.querySelector('#drErr');
    if (!inp.value || inp.value < inp.min) { err.textContent = 'Pick a future date.'; err.classList.remove('d-none'); return; }
    var fd = new FormData();
    fd.append('csrf_token', csrf());
    fd.append('kind', current.kind); fd.append('id', current.id); fd.append('new_date', inp.value);
    var btn = m.querySelector('#drSave'); btn.disabled = true;
    fetch('/date-reminders/extend', { method: 'POST', body: fd, credentials: 'same-origin', headers: { 'X-CSRF-Token': csrf() } })
      .then(function (r) { return r.json().catch(function () { return { ok: false, error: 'Your session may have expired. Reload the page.' }; }); })
      .then(function (d) {
        btn.disabled = false;
        if (!d.ok) { err.textContent = d.error || 'Could not save.'; err.classList.remove('d-none'); return; }
        bootstrap.Modal.getOrCreateInstance(m).hide();
        Array.prototype.forEach.call(stack().querySelectorAll('.dr-toast'), function (o) {
          if (o.getAttribute('data-kind') === current.kind && o.getAttribute('data-id') === current.id) o.remove();
        });
        if (window.showTopToast) window.showTopToast('success', d.message);
        // any date shown on the page for this record ([data-dr-date="kind:id"]) updates in place
        Array.prototype.forEach.call(document.querySelectorAll('[data-dr-date="' + current.kind + ':' + current.id + '"]'), function (el) { el.textContent = d.date_text; });
        document.dispatchEvent(new CustomEvent('oxy:date-extended', { detail: { kind: current.kind, id: current.id, date: d.date, date_text: d.date_text } }));
      })
      .catch(function () { btn.disabled = false; err.textContent = 'Could not save. Try again.'; err.classList.remove('d-none'); });
  }

  setTimeout(poll, 3000);
  setInterval(poll, POLL_MS);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) poll(); });
})();
