/* Top-bar Search / Scan Tag Number (2026-10-24) — every page, see base.html.
 *
 * Type part of a Tag Number or Serial Number: a one-line-per-device dropdown
 * (Tag | Lot | CPU | RAM | Storage | Grade | Stage) opens centred under the
 * box. Click a row or press Enter to open the tag in the Search Tags modal
 * (templates/_search_tags_modal.html) on the current page. Arrow keys move the
 * highlight, Esc / click outside closes.
 *
 * Scanner: types the tag and Enter faster than the dropdown loads, so Enter
 * with nothing highlighted looks the tag up at once — exact match or a single
 * result opens it, anything else shows the dropdown. The box text is selected
 * on Enter and on focus so the next scan overwrites it; the opened tag is kept
 * in sessionStorage and shown, selected, in the box on its device page.
 *
 * Data: GET /devices/api/quick-search?q= (routers/devices.py).
 *
 * Invoice Number (2026-12-02, Pankaj): typing or scanning an Invoice Number
 * (the Code128 on the Tax Invoice) also asks GET /invoices/api/by-number; a
 * match shows an "Invoice · N tags" row on top of the dropdown, and Enter /
 * a scan opens the Invoice Tags modal listing every tag on it, 12 per page.
 * Document barcodes (2026-12-03, Pankaj): the same lookup also matches a
 * Rental Number (Rental Summary, Returnable Summary, Returnable Challan), and
 * since 2026-12-04 a Block / Hold ID (the Block Tags barcode label). The
 * modal shows the document's details, buttons to open each printed document
 * (Tax Invoice + Delivery Challan, or Summary + Challan) and its tags.
 *
 * Model names and Quotation / PO / SO numbers (2026-12-11, Pankaj): matching
 * models show a "Model · N in stock" row (opens the modal with the model's
 * tags, by stage and grade — GET /devices/api/model-summary); a Procurement
 * or Telecaller Quotation, Purchase Order or Sales Order number (the barcode
 * on its PDF) opens the modal with its details, line items and PDF button.
 */
(function () {
  var input = document.getElementById('tbSearch');
  var wrap = document.getElementById('tbSearchWrap');
  if (!input || !wrap) return;

  var KEY = 'tbSearchLastTag';
  var menu = document.createElement('div');
  menu.id = 'tbSearchMenu';
  menu.setAttribute('role', 'listbox');
  menu.hidden = true;
  wrap.appendChild(menu);

  var results = [];
  var models = [];       // [{brand, model, count}] (2026-12-11)
  var active = -1;
  var seq = 0;          // request counter — a slower, older response is ignored
  var timer = null;

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function store(tag) {
    try { sessionStorage.setItem(KEY, tag); } catch (e) { /* storage blocked: fine */ }
  }
  function stored() {
    try { return sessionStorage.getItem(KEY) || ''; } catch (e) { return ''; }
  }
  // Opens the tag in the shared Search Tags modal on the current page
  // (2026-11-08) — no redirect. Falls back to the device page if the modal
  // isn't on this page.
  function open(tag) {
    if (!tag) return;
    store(tag);
    close();
    if (typeof window.openSearchTagsModal === 'function') {
      var m = document.getElementById('searchTagsModal');
      if (m) m.dataset.fromTopbar = '1';
      input.blur();
      window.openSearchTagsModal(tag);
      return;
    }
    window.location.href = '/devices/' + encodeURIComponent(tag);
  }
  function close() {
    menu.hidden = true;
    active = -1;
  }
  function highlight(i) {
    var rows = menu.querySelectorAll('.tbs-row');
    rows.forEach(function (r, n) { r.classList.toggle('active', n === i); });
    active = i;
    if (rows[i] && rows[i].scrollIntoView) rows[i].scrollIntoView({ block: 'nearest' });
  }
  // The dropdown's rows, top to bottom: document, models, tags.
  function rowList() {
    var out = [];
    if (invoice) out.push({ t: 'inv' });
    models.forEach(function (m, i) { out.push({ t: 'model', i: i }); });
    results.forEach(function (r, i) { out.push({ t: 'tag', i: i }); });
    return out;
  }
  function activate(item) {
    if (!item) return;
    if (item.t === 'inv') openInvoice(invoice);
    else if (item.t === 'model') openModel(models[item.i]);
    else open(results[item.i].barcode);
  }
  function modelRows() {
    return models.map(function (m, i) {
      return '<div class="tbs-row tbs-inv" role="option" data-m="' + i + '">' +
        '<span class="tbs-tag"><i class="bi bi-laptop me-1"></i>' + esc(m.model) + '</span>' +
        '<span style="grid-column:span 5">' + esc(m.brand ? m.brand + ' · ' : '') + m.count + ' in stock</span>' +
        '<span class="tbs-stage"><span class="badge bg-info text-dark">Model</span></span></div>';
    }).join('');
  }
  function openModel(m) {
    if (!m) return;
    fetch('/devices/api/model-summary?model=' + encodeURIComponent(m.model) + '&brand=' + encodeURIComponent(m.brand || ''),
          { credentials: 'same-origin' })
      .then(function (r) { return r.ok ? r.json() : { found: false }; })
      .then(function (d) { if (d && d.found) openInvoice(d); })
      .catch(function () {});
  }
  var invoice = null;      // matched document {kind, label, number, info[], docs[], columns[], tags[]}, or null
  function invRow() {
    if (!invoice) return '';
    return '<div class="tbs-row tbs-inv" role="option" data-inv="1">' +
      '<span class="tbs-tag"><i class="bi bi-' + docIcon(invoice) + ' me-1"></i>' + esc(invoice.number || invoice.invoice_no) + '</span>' +
      '<span style="grid-column:span 5">' + esc(invoice.label || 'Invoice') + ' · ' + invoice.count + ' tag' + (invoice.count === 1 ? '' : 's') +
      (invoice.customer ? ' · ' + esc(invoice.customer) : '') + '</span>' +
      '<span class="tbs-stage"><span class="badge bg-primary">' + esc(invoice.label || 'Invoice') + '</span></span></div>';
  }
  function docIcon(d) {
    if (d && d.kind === 'block') return 'lock';            // Block / Hold ID (2026-12-04)
    return d && d.kind && d.kind !== 'invoice' ? 'box-arrow-up-right' : 'receipt';
  }
  function render() {
    if (!results.length && (invoice || models.length)) {
      menu.innerHTML = invRow() + modelRows();
      active = -1; menu.hidden = false; return;
    }
    if (!results.length) {
      menu.innerHTML = '<div class="tbs-empty">No tag found</div>';
    } else {
      menu.innerHTML = invRow() + modelRows() + results.map(function (r, i) {
        return '<div class="tbs-row" role="option" data-i="' + i + '">' +
          '<span class="tbs-tag">' + esc(r.barcode) + '</span>' +
          '<span>' + esc(r.lot_number) + '</span>' +
          '<span class="tbs-cpu" title="' + esc(r.cpu) + '">' + esc(r.cpu) + '</span>' +
          '<span>' + esc(r.ram) + '</span>' +
          '<span>' + esc(r.storage) + '</span>' +
          '<span>' + esc(r.grade) + '</span>' +
          '<span class="tbs-stage"><span class="badge bg-' + esc(r.stage_color || 'secondary') + '">' + esc(r.stage) + '</span></span>' +
          '</div>';
      }).join('');
    }
    active = -1;
    menu.hidden = false;
  }
  var invSeq = 0;
  function invLookup(q) {
    var my = ++invSeq;
    if (q.length < 3) return Promise.resolve(null);
    return fetch('/invoices/api/by-number?q=' + encodeURIComponent(q), { credentials: 'same-origin' })
      .then(function (r) { return r.ok ? r.json() : { found: false }; })
      .then(function (d) { return my === invSeq ? (d && d.found ? d : null) : undefined; })
      .catch(function () { return my === invSeq ? null : undefined; });
  }

  // ── Invoice Tags modal (2026-12-02): every tag on the invoice, 12 per page ──
  var PER = 12, invPage = 1, invModal = null;
  function invModalEl() {
    var el = document.getElementById('invoiceTagsModal');
    if (el) return el;
    el = document.createElement('div');
    el.className = 'modal fade'; el.id = 'invoiceTagsModal'; el.tabIndex = -1;
    el.innerHTML =
      '<div class="modal-dialog modal-xl modal-dialog-scrollable"><div class="modal-content">' +
      '<div class="modal-header"><h5 class="modal-title"><i class="bi bi-receipt me-2" data-inv-icon></i><span data-inv-label>Invoice</span> <span class="font-monospace" data-inv-no></span>' +
      ' <span class="badge bg-secondary ms-2" data-inv-count></span></h5>' +
      '<button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button></div>' +
      '<div class="modal-body p-0">' +
      '<div class="px-3 pt-3 pb-2 border-bottom"><div class="small text-muted mb-2" data-inv-title></div>' +
      '<div class="row row-cols-2 row-cols-md-4 g-2 small mb-2" data-inv-info></div>' +
      '<div class="d-flex flex-wrap gap-2" data-inv-docs></div></div>' +
      '<div class="table-responsive"><table class="table table-sm table-hover align-middle mb-0">' +
      '<thead data-inv-head><tr><th style="width:56px">SL.</th><th>Tag Number</th><th>Brand</th><th>Model</th><th data-inv-c1>Sale No.</th><th data-inv-c2>Sold On</th><th>Stage</th></tr></thead>' +
      '<tbody data-inv-body></tbody></table></div></div>' +
      '<div class="modal-footer justify-content-between"><span class="small text-muted" data-inv-range></span>' +
      '<div class="btn-group btn-group-sm"><button type="button" class="btn btn-outline-secondary" data-inv-prev><i class="bi bi-chevron-left"></i></button>' +
      '<span class="btn btn-outline-secondary disabled" data-inv-page></span>' +
      '<button type="button" class="btn btn-outline-secondary" data-inv-next><i class="bi bi-chevron-right"></i></button></div></div>' +
      '</div></div>';
    document.body.appendChild(el);
    el.querySelector('[data-inv-prev]').addEventListener('click', function () { invPage--; drawInv(); });
    el.querySelector('[data-inv-next]').addEventListener('click', function () { invPage++; drawInv(); });
    el.addEventListener('click', function (e) {
      var a = e.target.closest('[data-inv-tag]');
      if (!a) return;
      e.preventDefault();
      var tag = a.getAttribute('data-inv-tag');
      el.addEventListener('hidden.bs.modal', function once() { el.removeEventListener('hidden.bs.modal', once); open(tag); });
      bootstrap.Modal.getOrCreateInstance(el).hide();
    });
    return el;
  }
  var invShown = null;
  function drawInv() {
    var el = invModalEl(), d = invShown;
    var lines = d.lines || null, list = lines || d.tags || [], n = list.length;
    var word = d.count_word || 'tag';
    var pages = Math.max(1, Math.ceil(n / PER));
    invPage = Math.min(Math.max(1, invPage), pages);
    var from = (invPage - 1) * PER;
    el.querySelector('[data-inv-no]').textContent = d.number || d.invoice_no;
    el.querySelector('[data-inv-label]').textContent = d.label || 'Invoice';
    el.querySelector('[data-inv-icon]').className = 'bi bi-' + docIcon(d) + ' me-2';
    el.querySelector('[data-inv-count]').textContent = n + ' ' + word + (n === 1 ? '' : 's');
    el.querySelector('[data-inv-title]').textContent = d.title || '';
    el.querySelector('[data-inv-info]').innerHTML = (d.info || []).map(function (kv) {
      return '<div class="col"><div class="text-muted">' + esc(kv[0]) + '</div><div class="fw-semibold text-break">' + esc(kv[1]) + '</div></div>';
    }).join('');
    el.querySelector('[data-inv-docs]').innerHTML = (d.docs || []).map(function (dl, i) {
      var isOpen = /^Open /.test(dl[0]);
      return '<a href="' + esc(dl[1]) + '" target="_blank" rel="noopener" class="btn btn-sm ' + (isOpen ? 'btn-outline-secondary' : 'btn-outline-primary') + '">' +
        '<i class="bi bi-' + (isOpen ? 'box-arrow-up-right' : 'printer') + ' me-1"></i>' + esc(dl[0]) + '</a>';
    }).join('');
    var head = el.querySelector('[data-inv-head]');
    if (lines) {
      head.innerHTML = '<tr><th style="width:56px">SL.</th><th>Item</th><th>Details</th><th class="text-end">Qty</th><th class="text-end">Unit Price</th><th class="text-end">Total</th></tr>';
      el.querySelector('[data-inv-body]').innerHTML = lines.slice(from, from + PER).map(function (l, i) {
        return '<tr><td>' + (from + i + 1) + '</td><td class="fw-semibold">' + esc(l.name) + '</td>' +
          '<td class="small text-muted">' + esc(l.detail) + '</td><td class="text-end">' + esc(l.qty) + '</td>' +
          '<td class="text-end">' + esc(l.price) + '</td><td class="text-end">' + esc(l.total) + '</td></tr>';
      }).join('');
    } else {
    head.innerHTML = '<tr><th style="width:56px">SL.</th><th>Tag Number</th><th>Brand</th><th>Model</th><th data-inv-c1></th><th data-inv-c2></th><th>Stage</th></tr>';
    var cols = d.columns || ['Sale No.', 'Sold On'];
    el.querySelector('[data-inv-c1]').textContent = cols[0];
    el.querySelector('[data-inv-c2]').textContent = cols[1];
    el.querySelector('[data-inv-body]').innerHTML = d.tags.slice(from, from + PER).map(function (t, i) {
      return '<tr><td>' + (from + i + 1) + '</td>' +
        '<td><a href="/devices/' + encodeURIComponent(t.barcode) + '" class="font-monospace fw-semibold text-decoration-none" data-inv-tag="' + esc(t.barcode) + '">' + esc(t.barcode) + '</a></td>' +
        '<td>' + esc(t.brand) + '</td><td>' + esc(t.model) + '</td><td>' + esc(t.sale_number) + '</td>' +
        '<td>' + esc(t.sold_at) + '</td><td><span class="badge bg-secondary">' + esc(t.stage) + '</span></td></tr>';
    }).join('');
    }
    el.querySelector('[data-inv-range]').textContent = n ? ('Showing ' + (from + 1) + '–' + Math.min(n, from + PER) + ' of ' + n) : '';
    el.querySelector('[data-inv-page]').textContent = invPage + ' / ' + pages;
    el.querySelector('[data-inv-prev]').disabled = invPage <= 1;
    el.querySelector('[data-inv-next]').disabled = invPage >= pages;
  }
  function openInvoice(d) {
    if (!d || !window.bootstrap) return;
    close(); input.blur();
    invShown = d; invPage = 1;
    drawInv();
    bootstrap.Modal.getOrCreateInstance(invModalEl()).show();
  }

  function lookup(q) {
    var my = ++seq;
    return fetch('/devices/api/quick-search?q=' + encodeURIComponent(q), { credentials: 'same-origin' })
      .then(function (r) { return r.ok ? r.json() : { results: [] }; })
      .then(function (d) { if (my !== seq) return null; models = d.models || []; return d.results || []; })
      .catch(function () { return my === seq ? [] : null; });
  }

  input.addEventListener('input', function () {
    clearTimeout(timer);
    var q = input.value.trim();
    if (q.length < 2) { seq++; invSeq++; results = []; models = []; invoice = null; close(); return; }
    timer = setTimeout(function () {
      Promise.all([lookup(q), invLookup(q)]).then(function (out) {
        if (out[0] === null) return;       // stale
        results = out[0];
        if (out[1] !== undefined) invoice = out[1];
        render();
      });
    }, 200);
  });

  input.addEventListener('keydown', function (e) {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      var n = rowList().length;
      if (menu.hidden || !n) return;
      e.preventDefault();
      highlight(e.key === 'ArrowDown' ? (active + 1) % n : (active - 1 + n) % n);
    } else if (e.key === 'Escape') {
      close();
    } else if (e.key === 'Enter') {
      e.preventDefault();
      input.select();                    // next scan overwrites this one
      if (!menu.hidden && active >= 0) {
        var it = rowList()[active];
        if (it) { activate(it); return; }
      }
      var q = input.value.trim();
      if (q.length < 2) return;
      clearTimeout(timer);
      Promise.all([lookup(q), invLookup(q)]).then(function (out) {
        var res = out[0];
        if (res === null) return;
        results = res;
        if (out[1] !== undefined) invoice = out[1];
        var exact = res.filter(function (r) { return r.exact; });
        if (exact.length) { open(exact[0].barcode); return; }
        if (invoice) { openInvoice(invoice); return; }    // a scanned document barcode (invoice / rental)
        if (res.length === 1) { open(res[0].barcode); return; }
        // Exactly one model, named in full: open it straight away.
        if (!res.length && models.length === 1 && models[0].model.toUpperCase() === q.toUpperCase()) { openModel(models[0]); return; }
        render();
      });
    }
  });

  input.addEventListener('focus', function () {
    input.select();
    if ((results.length || invoice || models.length) && input.value.trim().length >= 2) menu.hidden = false;
  });
  // A click that focuses the box keeps the focus selection (its mouseup would
  // otherwise clear it); later clicks place the caret normally.
  var clickFocus = false;
  input.addEventListener('mousedown', function () { clickFocus = document.activeElement !== input; });
  input.addEventListener('mouseup', function (e) { if (clickFocus) { e.preventDefault(); clickFocus = false; } });

  menu.addEventListener('mousedown', function (e) { e.preventDefault(); });   // keep focus in the box
  menu.addEventListener('click', function (e) {
    var row = e.target.closest('.tbs-row');
    if (!row) return;
    if (row.hasAttribute('data-inv')) { openInvoice(invoice); return; }
    if (row.hasAttribute('data-m')) { openModel(models[+row.getAttribute('data-m')]); return; }
    open(results[+row.getAttribute('data-i')].barcode);
  });
  menu.addEventListener('mousemove', function (e) {
    var row = e.target.closest('.tbs-row');
    if (!row) return;
    var rows = Array.prototype.slice.call(menu.querySelectorAll('.tbs-row'));
    highlight(rows.indexOf(row));
  });
  document.addEventListener('mousedown', function (e) {
    if (!wrap.contains(e.target)) close();
  });

  // Phones (2026-12-04, Pankaj): the box sits narrow in the second row of the
  // top bar; tapping it expands it over the whole row, the X (or Esc, or
  // leaving it empty) shrinks it back.
  var bar = wrap.closest('.topbar');
  var openBtn = document.getElementById('tbSearchOpen'), closeBtn = document.getElementById('tbSearchClose');
  var phone = window.matchMedia('(max-width: 1179.98px), (pointer: coarse) and (max-height: 500px)');
  // Open in the same place (2026-12-05): the open box covers the row exactly
  // (its top and its tallest item) instead of a fixed bottom offset.
  function openAtRow() {
    if (!bar || bar.classList.contains('tb-search-open')) return;
    // The row = every top-bar item level with the box, measured after the box
    // is lifted out of it (the other items settle a little lower then); the
    // open box spans the tallest of them, so no button edge shows around it.
    var r = wrap.getBoundingClientRect(), mid = r.top + r.height / 2;
    bar.classList.add('tb-search-open');
    var t = Infinity, b = -Infinity;
    bar.querySelectorAll(':scope > *, :scope > .tb-right > *').forEach(function (el) {
      if (el === wrap || el.contains(wrap)) return;
      var q = el.getBoundingClientRect();
      if (q.height && q.top <= mid + 8 && q.bottom >= mid - 8) { t = Math.min(t, q.top); b = Math.max(b, q.bottom); }
    });
    if (t === Infinity) { t = r.top; b = r.bottom; }
    bar.style.setProperty('--tbs-top', '0px');
    var wr = wrap.getBoundingClientRect(), base = wr.top;      // where top:0 lands
    // the right-hand group is drawn smaller on phones (CSS zoom): screen px -> CSS px
    var z = (wr.height / parseFloat(getComputedStyle(wrap).height)) || 1;
    bar.style.setProperty('--tbs-top', ((t - base) / z) + 'px');
    bar.style.setProperty('--tbs-h', ((b - t) / z) + 'px');
    bar.style.setProperty('--tbs-bg', getComputedStyle(bar).backgroundColor);   // gap beside the X hides the row
  }
  function showFloat() { if (bar) { openAtRow(); input.focus(); } }
  function hideFloat() { if (bar) { bar.classList.remove('tb-search-open'); close(); input.blur(); } }
  if (openBtn) openBtn.addEventListener('click', showFloat);
  input.addEventListener('focus', function () { if (phone.matches) openAtRow(); });
  input.addEventListener('blur', function () {
    setTimeout(function () {
      if (bar && phone.matches && !input.value.trim() && document.activeElement !== input) bar.classList.remove('tb-search-open');
    }, 150);
  });
  if (closeBtn) {
    // Close on the first touch (2026-12-05): on phones the keyboard starts to
    // close when the X is touched, the bar moves, and the later click missed.
    // The click that follows the touch is swallowed, so it can't land on the
    // button that was under the open box (bell, Raise Ticket...).
    var swallowUntil = 0;
    document.addEventListener('click', function (e) {
      if (Date.now() < swallowUntil) { swallowUntil = 0; e.preventDefault(); e.stopPropagation(); }
    }, true);
    closeBtn.addEventListener('pointerdown', function (e) {
      if (!bar || !bar.classList.contains('tb-search-open')) return;
      e.preventDefault(); hideFloat(); swallowUntil = Date.now() + 700;
      bar.classList.add('tbs-closing');
      setTimeout(function () { bar.classList.remove('tbs-closing'); }, 700);
    });
    closeBtn.addEventListener('mousedown', function (e) { e.preventDefault(); });
    closeBtn.addEventListener('click', hideFloat);
  }
  input.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && bar && bar.classList.contains('tb-search-open') && menu.hidden) hideFloat();
  });

  // Small desktops, 1180–1365px (2026-12-07, Pankaj): the box sits 120px wide
  // in the top bar so the page title has room; clicked, it widens to 240px in
  // place and the page title gives way (ends in "…"). Esc, or leaving it
  // empty, shrinks it back. Width rules: theme-a2.css.
  var compact = window.matchMedia('(min-width: 1180px) and (max-width: 1365.98px)');
  function wideOn() { if (bar && compact.matches) bar.classList.add('tb-search-wide'); }
  function wideOff() { if (bar) bar.classList.remove('tb-search-wide'); }
  input.addEventListener('focus', wideOn);
  input.addEventListener('blur', function () {
    setTimeout(function () {
      if (document.activeElement !== input && !input.value.trim()) wideOff();
    }, 150);
  });
  input.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && bar && bar.classList.contains('tb-search-wide') && menu.hidden) { input.blur(); }   // shrinks if empty
  });
  (compact.addEventListener ? compact.addEventListener('change', wideOff) : compact.addListener(wideOff));

  // On the device page just opened from here: show its tag, ready for the next scan.
  var m = window.location.pathname.match(/^\/devices\/([^/]+)\/?$/);
  var last = stored();
  if (m && last) {
    var onPage = '';
    try { onPage = decodeURIComponent(m[1]); } catch (e) { onPage = m[1]; }
    if (onPage.toUpperCase() === last.toUpperCase()) {
      input.value = last;
      input.focus();
      input.select();
    }
  }
})();
