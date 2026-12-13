/* OxyPC Assistant — help chatbot on every page (2026-12-08, Pankaj).
   Ask in words, a tag number or any ID; click an item to go deeper; files
   download from here; "export ..." opens a filter form for a CSV download.
   All answers come from /assistant/* (read-only, permission-checked). */
(function () {
  'use strict';
  if (window.__oxa) return; window.__oxa = true;
  // Master Data → Global Visibility → "Floating button" switch (2026-12-08)
  var FAB_ON = !((document.currentScript || document.querySelector('script[src*="assistant.js"]') || {dataset: {}}).dataset.fab === '0');
  // Whole chat kept (2026-12-08, Pankaj): per user in this browser; each message is
  // removed 1 hour after it was sent, or all at once with the Clear button.
  var TTL = 60 * 60 * 1000, history = [];
  var ME = document.currentScript || document.querySelector('script[src*="assistant.js"]');
  var who = (ME && ME.dataset.user) || ((document.getElementById('oxaTopBtn') || {}).dataset || {}).user || '';
  var KEY = 'oxaChat:v2:' + who;

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function icon(name) { var i = el('i', 'bi ' + (name || 'bi-dot')); return i; }
  // C3 icon: open box with a big gold sparkle rising (2026-12-08, Pankaj)
  function logo() {
    var NS = 'http://www.w3.org/2000/svg', svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', '8 10 56 56'); svg.setAttribute('class', 'oxa-ico'); svg.setAttribute('aria-hidden', 'true');
    var box = document.createElementNS(NS, 'path');
    box.setAttribute('d', 'M21 41 V55 L36 62 L51 55 V41 L36 48Z M36 48 V62 M21 41 L11 37 M51 41 L61 37');
    box.setAttribute('fill', 'none'); box.setAttribute('stroke', '#ffc107');   // box gold like the sparkle (2026-12-13) box.setAttribute('stroke-width', '3.4');
    box.setAttribute('stroke-linejoin', 'round'); box.setAttribute('stroke-linecap', 'round');
    var sp = document.createElementNS(NS, 'path');
    sp.setAttribute('d', 'M36 15 Q38.4 24.6 48 27 Q38.4 29.4 36 39 Q33.6 29.4 24 27 Q33.6 24.6 36 15Z'); sp.setAttribute('fill', '#ffc107');
    svg.appendChild(box); svg.appendChild(sp); return svg;
  }
  // small gold sparkle badge that overlaps the top-left of every reply (2026-12-08)
  function spark() {
    // one SVG: ring + purple disc + gold sparkle share the same centre (12,12), so they can't drift apart
    var NS = 'http://www.w3.org/2000/svg', w = el('span', 'oxa-spark'), svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('aria-hidden', 'true');
    var ring = document.createElementNS(NS, 'circle'); ring.setAttribute('cx', '12'); ring.setAttribute('cy', '12'); ring.setAttribute('r', '12'); ring.setAttribute('class', 'oxa-spark-ring');
    var disc = document.createElementNS(NS, 'circle'); disc.setAttribute('cx', '12'); disc.setAttribute('cy', '12'); disc.setAttribute('r', '10'); disc.setAttribute('class', 'oxa-spark-disc');
    var p = document.createElementNS(NS, 'path');
    p.setAttribute('d', 'M12 5.5 Q13.3 10.7 18.5 12 Q13.3 13.3 12 18.5 Q10.7 13.3 5.5 12 Q10.7 10.7 12 5.5Z'); p.setAttribute('fill', '#ffc107');
    svg.appendChild(ring); svg.appendChild(disc); svg.appendChild(p); w.appendChild(svg); return w;
  }
  function fresh(list) { var cut = Date.now() - TTL; return (list || []).filter(function (h) { return (h.t || 0) >= cut; }); }
  function save() {
    history = fresh(history);
    for (var n = history.length; n > 0; n = Math.floor(n / 2)) {   // too big for storage → keep the newest half
      try { localStorage.setItem(KEY, JSON.stringify(history.slice(-n))); return; } catch (e) { /* full or off */ }
    }
    try { localStorage.removeItem(KEY); } catch (e) { /* storage off */ }
  }
  function load() { try { return fresh(JSON.parse(localStorage.getItem(KEY) || '[]')); } catch (e) { return []; } }
  try { sessionStorage.removeItem('oxaChat:v1'); } catch (e) { /* old copy */ }

  // name from White-label Settings (2026-12-12)
  var ANAME = (window.OXY_BRAND || {}).assistant || 'OxyPC Assistant';
  // ── shell ──
  var fab = el('button', 'oxa-fab'); fab.type = 'button'; fab.title = 'Ask ' + ANAME; fab.setAttribute('aria-label', 'Open assistant');
  fab.appendChild(logo());
  var box = el('div', 'oxa'); box.setAttribute('role', 'dialog'); box.setAttribute('aria-label', ANAME);
  var head = el('div', 'oxa-head');
  head.appendChild(logo());
  var t = el('div', 'oxa-t', ANAME); t.appendChild(el('small', null, 'Available 24/7')); head.appendChild(t);
  function hbtn(ic, title, fn) { var b = el('button'); b.type = 'button'; b.title = title; b.appendChild(icon(ic)); b.addEventListener('click', fn); head.appendChild(b); return b; }
  // Wider and Clear chat show only once the user has asked something (2026-12-13)
  var wideBtn = hbtn('bi-arrows-angle-expand', 'Wider', function () { box.classList.toggle('oxa-wide'); });
  var clearBtn = hbtn('bi-trash3', 'Clear chat', function () { history = []; save(); body.textContent = ''; chatTools(); send(''); });
  function chatTools() {
    var on = !!body.querySelector('.oxa-me');
    wideBtn.hidden = clearBtn.hidden = !on;
    if (!on) box.classList.remove('oxa-wide');
  }
  hbtn('bi-x-lg', 'Close', close);
  var body = el('div', 'oxa-body'); chatTools();
  var foot = el('form', 'oxa-foot');
  var inp = el('input', 'form-control form-control-sm'); inp.placeholder = 'Ask: tag no., “sales today”, “KYC of …”, “export …”'; inp.maxLength = 300;
  inp.setAttribute('aria-label', 'Ask the assistant');
  var sb = el('button', 'btn btn-sm btn-primary'); sb.type = 'submit'; sb.appendChild(icon('bi-send-fill'));
  foot.appendChild(inp); foot.appendChild(sb);
  box.appendChild(head); box.appendChild(body); box.appendChild(foot);
  var back = el('div', 'oxa-back'); back.addEventListener('click', close);   // click outside closes the panel
  if (FAB_ON) document.body.appendChild(fab);
  document.body.appendChild(back); document.body.appendChild(box);

  function open() { box.classList.add('oxa-open'); back.classList.add('oxa-open'); fab.classList.add('oxa-hide'); if (!body.childNodes.length) restore(); setTimeout(function () { inp.focus(); }, 30); }
  function close() { box.classList.remove('oxa-open'); back.classList.remove('oxa-open'); fab.classList.remove('oxa-hide'); }
  // Feature Intro Modal (2026-12-08, Pankaj): 4-slide tour before the panel opens,
  // until this user clicks "Accept and Close" (static/js/feature_intro.js).
  var LOGO_SVG = '<svg viewBox="8 10 56 56" aria-hidden="true"><path d="M21 41 V55 L36 62 L51 55 V41 L36 48Z M36 48 V62 M21 41 L11 37 M51 41 L61 37" fill="none" stroke="#ffc107" stroke-width="3.4" stroke-linejoin="round" stroke-linecap="round"/><path d="M36 15 Q38.4 24.6 48 27 Q38.4 29.4 36 39 Q33.6 29.4 24 27 Q33.6 24.6 36 15Z" fill="#ffc107"/></svg>';
  var SPARK_SVG = '<svg class="fi-sp" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="12" fill="#fff"/><circle cx="12" cy="12" r="10" fill="#5a0d8f"/><path d="M12 5.5 Q13.3 10.7 18.5 12 Q13.3 13.3 12 18.5 Q10.7 13.3 5.5 12 Q10.7 10.7 12 5.5Z" fill="#ffc107"/></svg>';
  function introRow(t, m, pill, cls, link) { return '<div class="fi-row"><div><b>' + t + '</b><small>' + m + '</small></div><span class="fi-pill ' + (cls || '') + '">' + pill + '</span>' + (link ? '<i class="bi bi-box-arrow-up-right"></i>' : '') + '</div>'; }
  var INTRO = [
    { title: 'Meet ' + ANAME, text: 'Your data is one question away. Ask in plain words, any time — it answers from the app in seconds.',
      points: ['Available 24/7', 'Plain-word questions', 'Click any answer to go deeper'],
      visual: '<div class="fi-mk fi-chat"><div class="fi-chat-h">' + LOGO_SVG + '<div><b>' + ANAME + '</b><small>Available 24/7</small></div></div><div class="fi-chat-b">' +
        '<div class="fi-me">sales today</div><div class="fi-bot">' + SPARK_SVG + '<div>Sales today: <b>12 devices</b> · <b>₹4.8 Lk</b></div></div>' +
        '<div class="fi-me">KYC of Protaiga</div><div class="fi-bot">' + SPARK_SVG + '<div>Protaiga Global Pvt Ltd · <span class="fi-pill ok">Verified</span></div></div></div></div>' },
    { title: 'Find anything in seconds', text: 'Type a tag no., lot, quote, PO, SO, GRN, ticket or a name — the assistant finds it across the whole app.',
      points: ['Tags, lots and documents', 'Accounts, dealers and vendors', 'Opens the right page for you'],
      visual: '<div class="fi-mk"><div class="fi-search"><i class="bi bi-search"></i><span>ITFQ0F69F9I</span><span class="fi-cur"></span></div>' +
        '<div class="fi-chips"><span>Tag</span><span>Lot</span><span>Quote</span><span>PO</span><span>SO</span><span>GRN</span><span>Ticket</span></div>' +
        '<div class="fi-card"><div class="fi-ch"><i class="bi bi-upc-scan"></i> TAGS <span class="fi-cnt">3</span></div>' +
        introRow('ITFQ0F69F9I', 'Dell · Latitude 5490', 'Ready to Sale', '', 1) + introRow('4484210526L0812', 'HP · EliteBook 830 G7', 'In Repair', '', 1) +
        introRow('PO-DEAL-1020260001', 'Supplier deal', 'Pending', '', 1) + '</div></div>' },
    { title: 'Your items, your access', text: 'Ask “my deals” or “my vendors”. You only see what your role allows. Show All opens the full list with search.',
      points: ['“My …” shows your own items', 'Managers see their team', 'Permissions always apply'],
      visual: '<div class="fi-mk"><div class="fi-me">my deals</div><div class="fi-card"><div class="fi-ch"><i class="bi bi-briefcase"></i> MY DEALS <span class="fi-cnt">14</span></div>' +
        introRow('DEAL-0720260005', 'Protaiga Global · ₹7.0 Lk', 'Won', 'ok') + introRow('DEAL-0820260003', 'Test account · ₹600', 'Open') +
        introRow('DEAL-0920260011', 'Renew Circuits · ₹2.4 Lk', 'Open') +
        '<div class="fi-bar"><span class="fi-b"><i class="bi bi-list-ul"></i> Show All</span><span class="fi-b"><i class="bi bi-download"></i> Download</span></div></div>' +
        '<div class="fi-deny"><i class="bi bi-shield-lock"></i> You don’t have rights to access this information</div></div>' },
    { title: 'Export in one click', text: 'Say “export sales last month”, set the filters and download a CSV that opens in Excel.',
      points: ['Any list you can open', 'Date and status filters', 'Inactive items left out unless asked'],
      visual: '<div class="fi-mk"><div class="fi-me">export sales last month</div><div class="fi-card fi-form"><div class="fi-lbl">What to export</div><div class="fi-inp">Sales <i class="bi bi-chevron-down"></i></div>' +
        '<div class="fi-two"><div><div class="fi-lbl">From</div><div class="fi-inp">01 Nov 2026</div></div><div><div class="fi-lbl">To</div><div class="fi-inp">30 Nov 2026</div></div></div>' +
        '<div class="fi-dl"><i class="bi bi-download"></i> Download CSV</div></div>' +
        '<div class="fi-xls"><i class="bi bi-file-earmark-spreadsheet"></i> sales_nov_2026.csv <small>opens in Excel</small></div></div>' }
  ];
  function openFromUser() {   // a user click / shortcut: tour first (if due), then the panel
    if (!window.OxyIntro) { open(); return; }
    OxyIntro.run('assistant', INTRO, { accent: 'forest', label: ANAME + ' — what’s new' }).then(open);
  }
  fab.addEventListener('click', openFromUser);
  setInterval(function () {
    var before = history.length; history = fresh(history);
    if (history.length !== before) { save(); if (!history.length) { body.textContent = ''; chatTools(); if (box.classList.contains('oxa-open')) send(''); } }
  }, 60000);
  var top = document.getElementById('oxaTopBtn');   // top bar button, next to the bell
  [top, document.getElementById('oxaTopBtnM')].forEach(function (b) {   // desktop (after bell) + phone (next to status)
    if (b) { b.appendChild(logo()); b.addEventListener('click', function () { box.classList.contains('oxa-open') ? close() : openFromUser(); }); }
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && modal) { closeModal(); return; }
    if (e.key === 'Escape' && box.classList.contains('oxa-open')) close();
    if ((e.ctrlKey || e.metaKey) && e.key === '/') { e.preventDefault(); box.classList.contains('oxa-open') ? close() : openFromUser(); }
  });
  var MORE_RX = /^(please\s+)?(show|view|see|open|display|give)\s+(me\s+)?(all|more|full|everything|the\s+rest|rest)(\s+(of\s+)?(them|these|it|records|items|list|rows|data|results))?\s*[.!?]*$/i;
  foot.addEventListener('submit', function (e) {
    e.preventDefault(); var q = inp.value.trim(); if (!q) return; inp.value = '';
    if (MORE_RX.test(q)) {   // "show more" / "view all" on its own → full list of the last answer
      addMe(q);
      if (lastTable) { addBot({ text: 'Opening the full list of ' + lastTable.title.replace(/ \(.*\)$/, '') + '.' }); showAll(lastTable.t, lastTable.title); }
      else addBot({ text: 'Ask for a list first (e.g. “my deals”, “sales last month”), then “show all” opens it in full.' });
      return;
    }
    send(q);
  });

  function scroll() { body.scrollTop = body.scrollHeight; }
  function addMe(text, keep) {
    var m = el('div', 'oxa-msg oxa-me'); m.appendChild(el('div', 'oxa-bub', text)); body.appendChild(m); scroll(); chatTools();
    if (keep !== false) { history.push({ me: text, t: Date.now() }); save(); }
  }
  function addBot(data, keep) {
    var m = el('div', 'oxa-msg oxa-bot'), b = el('div', 'oxa-bub'); b.appendChild(spark()); m.appendChild(b);
    if (keep === false) b.__restoring = true;   // old messages never re-open windows
    if (data && data.deny) b.classList.add('oxa-deny');   // no rights → light red
    render(b, data || {}); body.appendChild(m); scroll();
    if (keep !== false) { history.push({ bot: data, t: Date.now() }); save(); }
    return m;
  }
  function restore() {
    history = load();
    if (!history.length) { send(''); return; }
    body.appendChild(el('div', 'oxa-note', 'Chat history — messages clear 1 hour after they were sent, or with the bin button.'));
    history.forEach(function (h) { if (h.me) addMe(h.me, false); else addBot(h.bot, false); });
    scroll();
  }

  // ── talking to the server ──
  function get(url) {
    return fetch(url, { headers: { 'Accept': 'application/json' }, credentials: 'same-origin' })
      .then(function (r) { if (r.status === 401) throw new Error('Please sign in again.'); if (!r.ok) throw new Error('Server error ' + r.status); return r.json(); });
  }
  function typing() { var m = el('div', 'oxa-msg oxa-bot'), b = el('div', 'oxa-bub'), d = el('span', 'oxa-typing'); d.appendChild(el('i')); d.appendChild(el('i')); d.appendChild(el('i')); b.appendChild(spark()); b.appendChild(d); m.appendChild(b); body.appendChild(m); scroll(); return m; }
  function run(url, label) {
    if (label) addMe(label);
    var w = typing();
    get(url).then(function (d) { w.remove(); addBot(d); })
      .catch(function (e) { w.remove(); addBot({ text: 'Sorry — ' + e.message }); });
  }
  // The last question that was answered (2026-12-11): sent along as prev so a
  // short follow-up ("and last month?", "only grade A") carries on from it.
  function lastAsked() {
    for (var i = history.length - 1; i >= 0; i--) { if (history[i].bot && history[i].bot.asked) return history[i].bot.asked; }
    return '';
  }
  function send(q) { var pv = q ? lastAsked() : ''; if (q) addMe(q); var w = typing(); get('/assistant/ask?q=' + encodeURIComponent(q || '') + (pv ? '&prev=' + encodeURIComponent(pv) : '')).then(function (d) { w.remove(); addBot(d); }).catch(function (e) { w.remove(); addBot({ text: 'Sorry — ' + e.message }); }); }
  function askUrl(a) {
    var p = new URLSearchParams(); p.set('cat', a.cat); p.set('offset', a.offset || 0);
    Object.keys(a.filters || {}).forEach(function (k) { if (a.filters[k] !== '' && a.filters[k] != null) p.set('f_' + k, a.filters[k]); });
    return '/assistant/ask?' + p.toString();
  }
  function tableUrl(base, t) {
    var p = new URLSearchParams(); p.set('cat', t.cat);
    Object.keys(t.filters || {}).forEach(function (k) { var v = t.filters[k]; if (v !== '' && v != null) p.set(k, v); });
    return base + '?' + p.toString();
  }
  // "Show all" window: every record (up to 1,000) with a search box, Download and Close
  var modal = null, lastTable = null;
  function closeModal() { if (modal) { modal.remove(); modal = null; } }
  function showAll(t, title) {
    closeModal();
    modal = el('div', 'oxa-modal'); modal.setAttribute('role', 'dialog'); modal.setAttribute('aria-label', title);
    var dlg = el('div', 'oxa-mdlg'), hd = el('div', 'oxa-mhead');
    var ht = el('div', 'oxa-mtitle'); ht.appendChild(icon('bi-table')); ht.appendChild(document.createTextNode(' ' + String(title).replace(/ \(.*\)$/, '')));
    var cnt = el('span', 'oxa-n', '…'); ht.appendChild(cnt); hd.appendChild(ht);
    var q = el('input', 'form-control form-control-sm oxa-msearch'); q.type = 'search'; q.placeholder = 'Search in this table…'; q.setAttribute('aria-label', 'Search in this table');
    hd.appendChild(q);
    var dlb = el('a', 'btn btn-sm btn-success oxa-mbtn d-none'); dlb.setAttribute('download', ''); dlb.appendChild(icon('bi-download')); dlb.appendChild(document.createTextNode(' Download'));
    hd.appendChild(dlb);
    var cb = el('button', 'btn btn-sm oxa-mclose'); cb.type = 'button'; cb.title = 'Close'; cb.setAttribute('aria-label', 'Close'); cb.appendChild(icon('bi-x-lg'));
    cb.addEventListener('click', closeModal); hd.appendChild(cb);
    var bd = el('div', 'oxa-mbody'); bd.appendChild(el('div', 'oxa-mnote', 'Loading…'));
    var ft = el('div', 'oxa-mfoot');
    dlg.appendChild(hd); dlg.appendChild(bd); dlg.appendChild(ft); modal.appendChild(dlg); document.body.appendChild(modal);
    modal.addEventListener('click', function (e) { if (e.target === modal) closeModal(); });
    get(tableUrl('/assistant/table', t)).then(function (d) {
      if (!modal) return;
      if (d.error) { bd.textContent = ''; bd.appendChild(el('div', 'oxa-mnote oxa-deny', d.error)); return; }
      if (d.download) { dlb.href = d.download; dlb.classList.remove('d-none'); }
      var tbl = el('table', 'table table-sm table-hover mb-0 oxa-mtable'), th = el('thead'), tr = el('tr');
      d.columns.forEach(function (c) { tr.appendChild(el('th', null, c)); }); th.appendChild(tr); tbl.appendChild(th);
      var tb = el('tbody'); tbl.appendChild(tb);
      var trs = d.rows.map(function (r) {
        var row = el('tr'); r.cells.forEach(function (v) { row.appendChild(el('td', null, v)); });
        if (r.url) { row.classList.add('oxa-click'); row.title = 'Open'; row.addEventListener('click', function () { window.open(r.url, '_blank', 'noopener'); }); }
        row._t = r.cells.join(' ').toLowerCase(); tb.appendChild(row); return row;
      });
      bd.textContent = ''; bd.appendChild(tbl);
      function count(n) { cnt.textContent = n.toLocaleString('en-IN') + (n === d.rows.length ? '' : ' of ' + d.rows.length.toLocaleString('en-IN')); }
      count(d.rows.length);
      ft.textContent = d.capped ? 'Showing the latest 1,000 rows — use Download for all of them.' : 'Click a row to open it.';
      q.addEventListener('input', function () {
        var words = q.value.toLowerCase().split(/\s+/).filter(Boolean), n = 0;
        trs.forEach(function (row) { var ok = words.every(function (w) { return row._t.indexOf(w) >= 0; }); row.style.display = ok ? '' : 'none'; if (ok) n++; });
        count(n);
      });
      q.focus();
    }).catch(function (e) { if (modal) { bd.textContent = ''; bd.appendChild(el('div', 'oxa-mnote oxa-deny', 'Sorry — ' + e.message)); } });
  }
  // Learning (2026-12-11): the answer's id (qid) goes with the first record opened from
  // it and with its thumbs up / down, so the Assistant knows which answers helped.
  function lastQid() {
    for (var i = history.length - 1; i >= 0; i--) { if (history[i].bot && history[i].bot.qid) return history[i].bot.qid; if (history[i].me) break; }
    return '';
  }
  function openRef(ref, label) { var q = lastQid(); run('/assistant/open?ref=' + encodeURIComponent(ref) + (q ? '&qid=' + encodeURIComponent(q) : ''), label); }
  function thumbs(d) {
    var w = el('div', 'oxa-fb'); w.appendChild(el('span', null, 'Was this helpful?'));
    [[1, 'bi-hand-thumbs-up', 'Yes'], [-1, 'bi-hand-thumbs-down', 'No']].forEach(function (x) {
      var bt = el('button'); bt.type = 'button'; bt.title = x[2]; bt.setAttribute('aria-label', x[2]); bt.appendChild(icon(x[1]));
      if (d.fb === x[0]) bt.classList.add('on');
      bt.addEventListener('click', function () {
        var m = document.cookie.match(/(?:^|; )csrf_token=([^;]*)/), tok = m ? decodeURIComponent(m[1]) : '';
        var fd = new FormData(); fd.append('csrf_token', tok); fd.append('qid', d.qid); fd.append('value', x[0]);
        fetch('/assistant/feedback', { method: 'POST', body: fd, credentials: 'same-origin', headers: { 'X-CSRF-Token': tok } })
          .then(function (r) { if (!r.ok) return;
            d.fb = x[0]; save();
            w.querySelectorAll('button').forEach(function (o) { o.classList.toggle('on', o === bt); });
            w.firstChild.textContent = x[0] === 1 ? 'Thanks!' : 'Thanks \u2014 noted.'; })
          .catch(function () {});
      });
      w.appendChild(bt);
    });
    return w;
  }

  // ── rendering ──
  function render(b, d) {
    if (d.text) b.appendChild(el('div', 'oxa-text', d.text));
    if (d.detail) b.appendChild(detail(d.detail));
    (d.cards || []).forEach(function (c) { b.appendChild(card(c)); });
    if (d.form) b.appendChild(form(d.form));
    (d.links || []).forEach(function (l) {
      var a = el('a', 'oxa-pagebtn me-1' + (l.download ? ' oxa-dl' : '')); a.href = l.url;
      if (l.download) { a.setAttribute('download', ''); a.appendChild(icon('bi-download')); }
      else { a.target = '_blank'; a.rel = 'noopener'; a.appendChild(icon('bi-box-arrow-up-right')); }
      a.appendChild(document.createTextNode(' ' + l.name)); b.appendChild(a);
    });
    if (d.open_table && !b.__restoring) setTimeout(function () { showAll(d.open_table.t, d.open_table.title); }, 50);
    if (d.qid) b.appendChild(thumbs(d));
    if (d.chips && d.chips.length) {
      var cw = el('div', 'oxa-chips');
      d.chips.forEach(function (c) { var x = el('button', 'oxa-chip', c); x.type = 'button'; x.addEventListener('click', function () { send(c); }); cw.appendChild(x); });
      b.appendChild(cw);
    }
  }
  function files(list) {
    var w = el('div', 'oxa-files');
    (list || []).forEach(function (f) {
      var a = el('a', 'oxa-file'); a.href = f.url; a.appendChild(icon(f.kind === 'print' ? 'bi-printer' : 'bi-download'));
      a.appendChild(document.createTextNode(f.name));
      if (f.kind === 'print') { a.target = '_blank'; a.rel = 'noopener'; } else { a.setAttribute('download', ''); }
      a.addEventListener('click', function (e) { e.stopPropagation(); });
      w.appendChild(a);
    });
    return w;
  }
  function row(it) {
    var r = el('div', 'oxa-it'), l = el('div', 'oxa-l');
    l.appendChild(el('b', null, it.label));
    if (it.sub) l.appendChild(el('div', 'oxa-s', it.sub));
    if (it.files && it.files.length) l.appendChild(files(it.files));
    r.appendChild(l);
    if (it.badge) r.appendChild(el('span', 'oxa-badge', it.badge));
    if (it.url) {
      var g = el('a', 'oxa-go'); g.href = it.url; g.title = 'Open page'; g.target = '_blank'; g.rel = 'noopener'; g.appendChild(icon('bi-box-arrow-up-right'));
      g.addEventListener('click', function (e) { e.stopPropagation(); }); r.appendChild(g);
    }
    if (it.ref || it.ask) {
      r.classList.add('oxa-click'); r.tabIndex = 0;
      var go = function () { if (it.ref) openRef(it.ref, it.label); else run(askUrl(it.ask), it.label); };
      r.addEventListener('click', go);
      r.addEventListener('keydown', function (e) { if (e.key === 'Enter') go(); });
    }
    return r;
  }
  function card(c) {
    var w = el('div', 'oxa-card'), h = el('div', 'oxa-card-h');
    h.appendChild(icon(c.icon)); h.appendChild(document.createTextNode(c.title));
    if (c.total != null) h.appendChild(el('span', 'oxa-n', Number(c.total).toLocaleString('en-IN')));
    w.appendChild(h);
    (c.items || []).forEach(function (it) { w.appendChild(row(it)); });
    if (c.note) w.appendChild(el('div', 'oxa-it oxa-s', c.note));
    if (c.tags) { var tg = el('div', 'oxa-tags'); c.tags.forEach(function (x) { tg.appendChild(el('span', null, x)); }); w.appendChild(tg); }
    if (c.items && !c.items.length && !c.tags) w.appendChild(el('div', 'oxa-it', 'None'));
    // one button for every list (2026-12-08, Pankaj): "Show All" opens the full list in a window;
    // a related list inside a record (which only had "more") gets it too
    if (!c.table && c.more) c.table = { cat: c.more.cat, filters: c.more.filters || {} };
    if (c.table) lastTable = { t: c.table, title: c.title };
    if (c.table) {   // Show all (window with search) + Download (2026-12-08, Pankaj)
      var bar = el('div', 'oxa-cardbar');
      var sa = el('button', 'oxa-cbtn'); sa.type = 'button'; sa.appendChild(icon('bi-table')); sa.appendChild(document.createTextNode(' Show All'));
      sa.addEventListener('click', function () { showAll(c.table, c.title); });
      bar.appendChild(sa);
      if (c.table.dl) {
        var dl = el('a', 'oxa-cbtn oxa-cbtn-dl'); dl.href = tableUrl('/assistant/export', c.table); dl.setAttribute('download', '');
        dl.appendChild(icon('bi-download')); dl.appendChild(document.createTextNode(' Download')); bar.appendChild(dl);
      }
      w.appendChild(bar);
    }
    return w;
  }
  function detail(dt) {
    var w = el('div'), h = el('div', 'oxa-det-h');
    h.appendChild(icon(dt.icon));
    var tt = el('div'); tt.appendChild(el('div', 'oxa-dt', dt.title)); tt.appendChild(el('div', 'oxa-dk', dt.kind + (dt.sub ? ' · ' + dt.sub : '')));
    h.appendChild(tt);
    if (dt.badge) { var bg = el('span', 'oxa-badge ms-auto', dt.badge); h.appendChild(bg); }
    w.appendChild(h);
    if (dt.facts && dt.facts.length) {
      var dl = el('dl', 'oxa-facts');
      dt.facts.forEach(function (f) { dl.appendChild(el('dt', null, f[0])); dl.appendChild(el('dd', null, f[1])); });
      w.appendChild(dl);
    }
    if (dt.files && dt.files.length) { w.appendChild(el('div', 'oxa-dk mt-1', 'Files & documents')); w.appendChild(files(dt.files)); }
    (dt.groups || []).forEach(function (g) { w.appendChild(card(g)); });
    if (dt.url) { var a = el('a', 'oxa-pagebtn'); a.href = dt.url; a.target = '_blank'; a.rel = 'noopener'; a.appendChild(icon('bi-box-arrow-up-right')); a.appendChild(document.createTextNode('Open full page')); w.appendChild(a); }
    return w;
  }
  function form(f) {
    var w = el('form', 'oxa-form'), inputs = {};
    f.fields.forEach(function (fd) {
      var cell = el('div', fd.type === 'select' && fd.name === 'cat' ? 'oxa-full' : (fd.name === 'q' ? 'oxa-full' : ''));
      cell.appendChild(el('label', null, fd.label));
      var i;
      if (fd.type === 'select') {
        i = el('select', 'form-select form-select-sm');
        (fd.options || []).forEach(function (o) { var op = el('option', null, o[1]); op.value = o[0]; if (String(o[0]) === String(fd.value)) op.selected = true; i.appendChild(op); });
      } else { i = el('input', 'form-control form-control-sm'); i.type = fd.type === 'date' ? 'date' : 'text'; i.value = fd.value || ''; }
      i.name = fd.name; inputs[fd.name] = { input: i, cell: cell, only: fd.only };
      cell.appendChild(i); w.appendChild(cell);
    });
    function only() { var c = inputs.cat ? inputs.cat.input.value : ''; Object.keys(inputs).forEach(function (k) { var x = inputs[k]; if (x.only) x.cell.style.display = x.only === c ? '' : 'none'; }); }
    if (inputs.cat) inputs.cat.input.addEventListener('change', only); only();
    var btn = el('button', 'btn btn-sm btn-success oxa-full'); btn.type = 'submit'; btn.appendChild(icon('bi-download')); btn.appendChild(document.createTextNode(' ' + (f.submit || 'Download')));
    w.appendChild(btn);
    w.addEventListener('submit', function (e) {
      e.preventDefault();
      var p = new URLSearchParams(), c = inputs.cat ? inputs.cat.input.value : '';
      Object.keys(inputs).forEach(function (k) { var x = inputs[k]; if (x.only && x.only !== c) return; if (x.input.value) p.set(k, x.input.value); });
      var a = el('a'); a.href = f.action + '?' + p.toString(); a.setAttribute('download', ''); document.body.appendChild(a); a.click(); a.remove();
      addBot({ text: 'Your download has started. Ask again with other filters any time.' });
    });
    return w;
  }
})();
