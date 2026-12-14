/* Micro-interactions (2026-12-13, Pankaj approved the 44-item list).
   Adds the classes that static/css/motion.css animates. Loaded on every page
   from base.html, after the other shared scripts and before each page's own.
   Nothing here changes what a page does: it only adds movement around what
   already happens (a save, a scan, a sort, a new alert...). Numbers below are
   the items of the list. Users with "reduce motion" on get the end states
   without the movement.
   window.oxyMotion: ok(el), bad(el, msg), newRow(tr), hit(tr), pop(el) for pages. */
(function () {
  'use strict';
  var RM = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;
  function replay(el, cls, ms) {
    if (!el) return;
    el.classList.remove(cls); void el.offsetWidth; el.classList.add(cls);
    if (ms) setTimeout(function () { el.classList.remove(cls); }, ms);
  }
  function ready(fn) { if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', fn); else fn(); }
  var $ = window.jQuery;

  var M = window.oxyMotion = {
    ok: function (el) { if (!el) return; el.classList.remove('is-invalid'); replay(el, 'is-valid', 1100); },
    bad: function (el) { if (!el) return; el.classList.remove('is-valid'); replay(el, 'is-invalid', 1600); },
    newRow: function (tr) { if (tr && !RM) replay(tr, 'oxy-new', 2500); },
    hit: function (tr) { if (tr && !RM) replay(tr, 'oxy-hit', 1000); },
    pop: function (el) { if (el && !RM) replay(el, 'oxy-pop', 450); }
  };

  /* 40. Charts draw in once, same timing everywhere */
  if (window.Chart && Chart.defaults) {
    try { Chart.defaults.animation = Object.assign({}, Chart.defaults.animation, { duration: RM ? 0 : 700, easing: 'easeOutQuart' }); } catch (e) {}
  }

  /* 21. Thin loading line across the top while the next page loads */
  var line;
  function navStart() {
    if (!line) { line = document.createElement('div'); line.id = 'oxyNavLine'; document.body.appendChild(line); }
    line.classList.remove('on'); void line.offsetWidth; line.classList.add('on');
  }
  function navStop() { if (line) line.classList.remove('on'); }
  window.addEventListener('pageshow', function () { navStop(); unbusy(); });
  function isDownload(a) {
    var h = (a.getAttribute('href') || '');
    return a.hasAttribute('download') || /[\/_-](export|download)|[?&](export|format)=|\.(csv|xlsx|pdf|zip|gz|enc)(\?|$)/i.test(h);
  }
  document.addEventListener('click', function (e) {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var a = e.target.closest && e.target.closest('a[href]');
    if (!a) return;
    var href = a.getAttribute('href') || '';
    if (isDownload(a)) {                                                       /* 18 */
      // Same-tab downloads get the progress toast (download-progress.js, 2026-12-14);
      // links opening a new tab, other sites or the page's own handlers keep their way.
      var nt = a.target && a.target !== '_self';
      var same = true; try { var du = new URL(a.href, location.href); same = du.origin === location.origin && /^https?:$/.test(du.protocol); } catch (x) { same = false; }
      if (window.oxyDownload && !nt && same && !a.hasAttribute('data-no-progress')) {
        e.preventDefault(); window.oxyDownload(a.href); return;
      }
      exporting(a); return;
    }
    if (a.target && a.target !== '_self') return;
    if (!href || href.charAt(0) === '#' || /^(javascript|mailto|tel):/i.test(href) || a.hasAttribute('data-bs-toggle')) return;
    try { var u = new URL(a.href, location.href); if (u.origin !== location.origin) return;
          if (u.pathname === location.pathname && u.search === location.search && u.hash) return; } catch (x) { return; }
    if (a.closest('#sidebar')) { try { sessionStorage.setItem('oxySbIn', '1'); } catch (x) {} }   /* 19 */
    setTimeout(function () { if (!e.defaultPrevented) navStart(); }, 0);
  });

  /* 18. Export / download: moving bar on the button while the file is made */
  function exporting(el) {
    if (RM || el.classList.contains('oxy-exporting')) return;
    el.classList.add('oxy-exporting');
    setTimeout(function () { el.classList.remove('oxy-exporting'); }, 2800);
  }
  /* Export forms (POST, or GET to an export / download address) also get the toast.
     Runs on bubble, after the form's own handlers, and only if none cancelled it. */
  document.addEventListener('submit', function (e) {
    var form = e.target, btn = e.submitter;
    if (e.defaultPrevented || !window.oxyDownload || form.hasAttribute('data-no-progress')) return;
    if (form.target && form.target !== '_self') return;
    var act = form.getAttribute('action') || '';
    if (!/[\/_-](export|download)|[?&](export|format)=/i.test(act)) return;
    var fd; try { fd = new FormData(form, btn || undefined); } catch (x) { fd = new FormData(form); if (btn && btn.name) fd.append(btn.name, btn.value); }
    e.preventDefault(); e.stopImmediatePropagation();
    var url = form.action;
    if ((form.getAttribute('method') || 'get').toLowerCase() === 'get') {
      var u = new URL(url, location.href); fd.forEach(function (v, k) { if (typeof v === 'string') u.searchParams.append(k, v); });
      window.oxyDownload(u.toString());
    } else {
      window.oxyDownload(url, { method: 'POST', body: fd });
    }
  });
  document.addEventListener('click', function (e) {
    var b = e.target.closest && e.target.closest('button');
    if (b && /\b(export|download)\b/i.test(b.textContent || '') && !b.hasAttribute('data-bs-toggle') && !b.closest('.modal-header') && b.type !== 'submit') exporting(b);
  });

  /* 6. Save / submit: spinner on the button while the page saves; 9. the row folds away
     when its remove / trash form is sent; 21. loading line. Runs after the page's own
     submit handlers (setTimeout 0) and only when the submit wasn't cancelled. */
  var busy = [];
  function unbusy() {
    busy.forEach(function (b) { b.classList.remove('oxy-busy'); var s = b.querySelector('.oxy-spin'); if (s) s.remove(); });
    busy = [];
  }
  document.addEventListener('submit', function (e) {
    var form = e.target, btn = e.submitter;
    setTimeout(function () {
      if (e.defaultPrevented) return;
      if ((form.getAttribute('method') || 'get').toLowerCase() === 'get') { navStart(); return; }
      var tr = form.closest('tr'), act = (form.getAttribute('action') || '') + ' ' + ((btn && btn.textContent) || '');
      if (tr && /delete|trash|remove/i.test(act) && !RM) tr.classList.add('oxy-gone');
      if (form.target && form.target !== '_self') return;
      var dl = /export|download/i.test(form.getAttribute('action') || '');
      if (btn && dl) { exporting(btn); return; }                // a file comes back, the page stays (item 18)
      uploadProgress(form, btn);                                 // a CSV / Excel import: progress panel (3)
      if (btn && btn.matches('button') && !btn.classList.contains('oxy-busy') && !btn.classList.contains('btn-close')) {
        btn.classList.add('oxy-busy');
        if ((btn.textContent || '').trim()) {                   // icon-only buttons keep their size: no spinner
          var s = document.createElement('span'); s.className = 'oxy-spin'; s.setAttribute('aria-hidden', 'true');
          btn.insertBefore(s, btn.firstChild);
        }
        busy.push(btn);
        setTimeout(unbusy, 12000);     // a page that stays: give the button back
      }
      navStart();
    }, 0);
  }, false);
  /* 3. Upload progress (2026-12-13, Pankaj): a form that sends a CSV / Excel file
     shows a panel under its buttons: file name, row count (counted here, CSV only),
     then a bar — "Uploading…" and "Checking N rows…" — until the result page opens.
     The server's own work can't be measured from here, so the bar eases towards
     the end and waits there; the result page then shows the real counts. */
  function uploadProgress(form, btn) {
    var fi = [].slice.call(form.querySelectorAll('input[type=file]')).filter(function (i) { return i.files && i.files.length; })[0];
    if (!fi) return;
    var f = fi.files[0];
    if (!/\.(csv|xlsx|xls|txt)$/i.test(f.name)) return;
    var rows = 0, panel = null, bar, msg, t0 = performance.now(), est = 4000, timer;
    function size(b) { return b > 1048576 ? (b / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(b / 1024)) + ' KB'; }
    function say() {
      if (!panel) return;
      var up = performance.now() - t0 < Math.min(2500, 600 + f.size / 2000);
      msg.textContent = up ? 'Uploading…' : (rows ? 'Checking ' + rows.toLocaleString('en-IN') + ' rows…' : 'Checking rows…');
    }
    if (/\.(csv|txt)$/i.test(f.name) && f.size < 30 * 1048576 && f.text) {
      f.text().then(function (t) {
        rows = Math.max(0, t.split(/\r?\n/).filter(function (l) { return l.trim(); }).length - 1);
        est = Math.min(60000, Math.max(3000, rows * 12));
        if (panel) { panel.querySelector('.oxy-up-n').textContent = ' · ' + rows.toLocaleString('en-IN') + ' rows'; say(); }
      }).catch(function () {});
    }
    setTimeout(function () {
      panel = document.createElement('div');
      panel.className = 'oxy-up'; panel.setAttribute('role', 'status'); panel.setAttribute('aria-live', 'polite');
      panel.innerHTML = '<div class="oxy-up-f"><i class="bi bi-file-earmark-spreadsheet"></i><span class="oxy-up-nm"></span><span class="oxy-up-n"></span><span class="oxy-up-s"></span></div>' +
        '<div class="oxy-up-bar"><i></i></div><div class="oxy-up-msg"></div>';
      panel.querySelector('.oxy-up-nm').textContent = f.name;
      panel.querySelector('.oxy-up-s').textContent = size(f.size);
      if (rows) panel.querySelector('.oxy-up-n').textContent = ' · ' + rows.toLocaleString('en-IN') + ' rows';
      bar = panel.querySelector('.oxy-up-bar i'); msg = panel.querySelector('.oxy-up-msg');
      var spot = (btn && btn.closest('.modal-footer, .d-flex, .text-end, .mt-3, .mb-3')) || btn;
      if (spot && form.contains(spot)) spot.insertAdjacentElement('afterend', panel); else form.appendChild(panel);
      say();
      timer = setInterval(function () {
        var p = Math.min(1, (performance.now() - t0) / est), w = 92 * (1 - Math.pow(1 - p, 2.2));
        bar.style.width = w.toFixed(1) + '%'; say();
      }, 120);
    }, 350);
    window.addEventListener('pageshow', function (ev) { if (ev.persisted && panel) { clearInterval(timer); panel.remove(); } }, { once: true });
    setTimeout(function () { if (panel) { clearInterval(timer); bar.style.width = '96%'; msg.textContent = 'Still working on a big file — please keep this page open.'; } }, 90000);
  }

  /* 6. tick on a button that saved without leaving the page (fetch saves show a success toast) */
  M.done = function (btn) {
    if (!btn) return;
    var s = btn.querySelector('.oxy-spin'); if (s) s.remove();
    btn.classList.remove('oxy-busy');
    var i = document.createElement('i'); i.className = 'bi bi-check2 oxy-done-ic'; i.setAttribute('aria-hidden', 'true');
    btn.insertBefore(i, btn.firstChild);
    setTimeout(function () { i.remove(); }, 1400);
  };

  /* 23. Light / dark switch fades. Capture phase: runs before the switch's own click. */
  document.addEventListener('click', function (e) {
    if (RM || !(e.target.closest && e.target.closest('#themeToggle'))) return;
    var h = document.documentElement;
    h.classList.add('oxy-theme-fade');
    setTimeout(function () { h.classList.remove('oxy-theme-fade'); }, 450);
  }, true);

  ready(function () {
    /* 19. Sidebar: the opened page slides into the highlight */
    try {
      if (sessionStorage.getItem('oxySbIn') && !RM) {
        var act = document.querySelector('#sidebar .nav-link.active');
        if (act) act.classList.add('oxy-sb-in');
      }
      sessionStorage.removeItem('oxySbIn');
    } catch (x) {}

    /* 12, 28: tabs and the Card / Table switch, also when a page builds them later */
    document.querySelectorAll('.nav-tabs').forEach(inkTabs);
    document.querySelectorAll('.mv-seg').forEach(inkSeg);
    new MutationObserver(function (ms) {
      ms.forEach(function (m) { m.addedNodes.forEach(function (n) {
        if (n.nodeType !== 1) return;
        if (n.matches('.mv-seg')) inkSeg(n); else if (n.querySelector && n.querySelector('.mv-seg')) n.querySelectorAll('.mv-seg').forEach(inkSeg);
        if (n.matches('.nav-tabs')) inkTabs(n);
      }); });
    }).observe(document.body, { childList: true, subtree: true });

    /* 17. Bell: badge bumps and the bell shakes when the count goes up */
    var nb = document.getElementById('notifBadge');
    if (nb) {
      var last = parseInt(nb.textContent, 10) || 0;
      new MutationObserver(function () {
        var n = parseInt(nb.textContent, 10) || 0;
        if (n > last && !nb.classList.contains('d-none') && !RM) {
          replay(nb, 'oxy-bump', 450);
          var bell = nb.parentElement && nb.parentElement.querySelector('i.bi');
          replay(bell, 'oxy-ring', 650);
        }
        last = n;
      }).observe(nb, { childList: true, characterData: true, subtree: true, attributes: true, attributeFilter: ['class'] });
    }

    /* 22. Online / offline badge pulses on a change */
    var sb = document.getElementById('serverStatusBadge');
    if (sb) {
      var st = sb.getAttribute('data-state');
      new MutationObserver(function () {
        var n = sb.getAttribute('data-state');
        if (st && n !== st && !RM) replay(sb, 'oxy-pulse', 950);
        st = n;
      }).observe(sb, { attributes: true, attributeFilter: ['data-state'] });
    }

    /* 16. Dashboard numbers count up once when they come into view. Tiles that
       arrive later (dashboard sections load after the page) are picked up too,
       during the first 15 seconds only — later refreshes don't count up. */
    if (!RM && 'IntersectionObserver' in window) {
      var CNT = '.oxt-count, .oxt-p-count, .oxt-s-count, .oxy-count-up';
      var io = new IntersectionObserver(function (es) {
        es.forEach(function (en) { if (en.isIntersecting) { io.unobserve(en.target); countUp(en.target); } });
      }, { threshold: .4 });
      var watch = function (root) {
        (root.matches && root.matches(CNT) ? [root] : []).concat([].slice.call(root.querySelectorAll ? root.querySelectorAll(CNT) : [])).forEach(function (el) {
          if (!el._oxyCnt && /^\s*[\d,]{1,9}\s*$/.test(el.textContent)) { el._oxyCnt = 1; io.observe(el); }
        });
      };
      watch(document);
      var mo = new MutationObserver(function (ms) { ms.forEach(function (m) { m.addedNodes.forEach(function (n) { if (n.nodeType === 1) watch(n); }); }); });
      mo.observe(document.body, { childList: true, subtree: true });
      setTimeout(function () { mo.disconnect(); }, 15000);
    }

    /* 4. New row: ?highlight=<number> (GRN, WorkID) or the number named in the
       green "saved" message, once its table has drawn */
    setTimeout(function () {
      var key = null;
      try { key = new URLSearchParams(location.search).get('highlight'); } catch (x) {}
      if (!key && M._lastSuccess) {
        var m = M._lastSuccess.match(/\b[A-Z0-9][A-Z0-9\-\/]{4,}\b/);
        if (m) key = m[0];
      }
      if (!key) return;
      var K = key.toUpperCase();
      var rows = document.querySelectorAll('table tbody tr');
      for (var i = 0; i < rows.length; i++) {
        var t = (rows[i].textContent || '').toUpperCase();
        if (t.indexOf(K) !== -1 && rows[i].offsetParent) { M.newRow(rows[i]); break; }
      }
    }, 900);
  });


  /* 12. Sliding underline under page tabs */
  function inkTabs(nav) {
    if (nav.classList.contains('oxy-inked') || nav.closest('.oxa')) return;
    nav.classList.add('oxy-inked');
    var ink = document.createElement('span'); ink.className = 'oxy-ink'; ink.setAttribute('aria-hidden', 'true');
    nav.appendChild(ink);
    function place() {
      var a = nav.querySelector('.nav-link.active');
      if (!a || !a.offsetWidth) { ink.style.width = '0'; return; }
      ink.style.left = a.offsetLeft + 'px'; ink.style.width = a.offsetWidth + 'px';
    }
    nav.addEventListener('shown.bs.tab', place);
    nav.addEventListener('click', function () { setTimeout(place, 0); });
    window.addEventListener('resize', place);
    if (window.ResizeObserver) new ResizeObserver(place).observe(nav);   // tabs that start hidden (card view, closed card)
    place(); setTimeout(place, 400);
  }
  /* 28. Card / Table switch: the highlight slides (the ink goes last so the
     switch's own buttons keep their order) */
  function inkSeg(seg) {
    if (seg.classList.contains('oxy-seg')) return;
    seg.classList.add('oxy-seg');
    var ink = document.createElement('span'); ink.className = 'oxy-seg-ink'; ink.setAttribute('aria-hidden', 'true');
    seg.appendChild(ink);
    function place() {
      var o = seg.querySelector('.mv-o.on');
      if (!o || !o.offsetWidth) { ink.style.width = '0'; return; }
      ink.style.left = o.offsetLeft + 'px'; ink.style.width = o.offsetWidth + 'px';
    }
    new MutationObserver(place).observe(seg, { subtree: true, attributes: true, attributeFilter: ['class'] });
    if (window.ResizeObserver) new ResizeObserver(place).observe(seg);
    place(); setTimeout(place, 300);
  }

  /* 16 */
  function countUp(el) {
    var txt = el.textContent.trim(), end = parseInt(txt.replace(/,/g, ''), 10);
    if (!end || end < 10) return;
    var fmt = function (n) { return txt.indexOf(',') !== -1 ? n.toLocaleString('en-IN') : String(n); };
    var t0 = performance.now(), d = Math.min(1100, 500 + String(end).length * 80);
    el.classList.add('oxy-counting');
    (function f(t) {
      var p = Math.min(1, (t - t0) / d), e = 1 - Math.pow(1 - p, 3);
      el.textContent = fmt(Math.round(end * e));
      if (p < 1) requestAnimationFrame(f); else { el.textContent = txt; el.classList.remove('oxy-counting'); }
    })(t0);
  }

  /* 11. A status badge whose text changes on the page flips over */
  if ('MutationObserver' in window && !RM) {
    new MutationObserver(function (ms) {
      for (var i = 0; i < ms.length; i++) {
        var t = ms[i].target, el = t.nodeType === 3 ? t.parentElement : t;
        if (!el || !el.classList || !el.classList.contains('badge') || el.id === 'notifBadge' || el.id === 'sidebarNotifBadge' || el.id === 'remBadge') continue;
        if (ms[i].type === 'childList' && !ms[i].removedNodes.length) continue;
        replay(el, 'oxy-flip', 420);
      }
    }).observe(document.documentElement, { subtree: true, characterData: true, childList: true });
  }

  /* 30. File fields glow while a file is dragged over them; green pop once chosen */
  document.addEventListener('dragenter', function (e) { var f = e.target.closest && e.target.closest('input[type=file]'); if (f) f.classList.add('oxy-drop'); });
  ['dragleave', 'drop'].forEach(function (ev) {
    document.addEventListener(ev, function (e) { var f = e.target.closest && e.target.closest('input[type=file]'); if (f) f.classList.remove('oxy-drop'); });
  });
  document.addEventListener('change', function (e) {
    var f = e.target;
    if (f.matches && f.matches('input[type=file]') && f.files && f.files.length) replay(f, 'oxy-file-ok', 1100);
  });

  /* 42. Drag lists: the dragged item tilts; the others glide to their new places */
  var dragList = null, dragPos = null;
  function positions(list) { var m = new Map(); Array.prototype.forEach.call(list.children, function (c) { m.set(c, c.getBoundingClientRect().top); }); return m; }
  document.addEventListener('dragstart', function (e) {
    var it = e.target.closest && e.target.closest('[draggable="true"]');
    if (!it || !it.parentElement) return;
    it.classList.add('oxy-dragging');
    dragList = it.parentElement; dragPos = positions(dragList);
    if (!RM && !dragList._oxyFlip) {
      dragList._oxyFlip = new MutationObserver(function () {
        if (!dragPos) return;
        var before = dragPos; dragPos = positions(dragList);
        Array.prototype.forEach.call(dragList.children, function (c) {
          var b = before.get(c); if (b === undefined || c.classList.contains('oxy-dragging')) return;
          var d = b - dragPos.get(c); if (!d) return;
          c.animate([{ transform: 'translateY(' + d + 'px)' }, { transform: 'none' }], { duration: 300, easing: 'cubic-bezier(.22,1,.36,1)' });
        });
      });
      dragList._oxyFlip.observe(dragList, { childList: true });
    }
  });
  document.addEventListener('dragend', function (e) {
    var it = e.target.closest && e.target.closest('[draggable="true"]');
    if (it) it.classList.remove('oxy-dragging');
    dragPos = null;
  });

  /* Global Tables (DataTables): 3 bulk bar, 5 skeleton, 43 sort */
  if ($) {
    /* 5. skeleton while a server-side table fetches its rows */
    $(document).on('processing.dt', function (e, settings, on) {
      var t = settings && settings.nTable;
      if (!t || !t.classList.contains('gtable') || RM) return;
      clearTimeout(t._oxySk);
      if (on) t._oxySk = setTimeout(function () { if (t.querySelector('tbody tr td:not(.dataTables_empty)')) t.classList.add('oxy-loading'); }, 150);
      else t.classList.remove('oxy-loading');
    });
    /* 43. rows fade in after a column sort */
    $(document).on('order.dt', function (e, settings) {
      var t = settings && settings.nTable;
      if (!t || RM || !t._oxyDrawn) return;
      t._oxySortPending = true;
    });
    $(document).on('draw.dt', function (e, settings) {
      var t = settings && settings.nTable;
      if (!t) return;
      if (t._oxySortPending) { t._oxySortPending = false; replay(t, 'oxy-sorted', 700); }
      t._oxyDrawn = true;
      bulkCount(t);
    });
  }

  /* 10. Copy (Pankaj 2026-12-13: no copy buttons). When text is copied the
     normal way (select, then Ctrl+C / the phone's Copy), a short toast with the
     timer bar confirms it. Not in text boxes, where copying is everyday typing. */
  document.addEventListener('copy', function (e) {
    var el = document.activeElement;
    if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.isContentEditable)) return;
    var txt = String(window.getSelection ? window.getSelection() : '').replace(/\s+/g, ' ').trim();
    if (!txt || !window.showTopToast) return;
    window.showTopToast('success', 'Copied: ' + (txt.length > 40 ? txt.slice(0, 40) + '…' : txt));
  });

  /* 3. Bulk-select bar: "N selected · Clear" springs up while rows are ticked */
  var bar, barTable;
  function bulkCount(t) {
    if (!t || !t.classList || !t.classList.contains('gtable')) return;
    var boxes = t.querySelectorAll('tbody input[type=checkbox]');
    if (!boxes.length) { if (barTable === t) showBar(0); return; }
    var n = 0; boxes.forEach(function (c) { if (c.checked) n++; });
    if (n || barTable === t) { barTable = t; showBar(n); }
  }
  function showBar(n) {
    if (!bar) {
      bar = document.createElement('div'); bar.className = 'oxy-bulk'; bar.setAttribute('role', 'status');
      bar.innerHTML = '<span><b class="oxy-bulk-n">0</b> selected</span><button type="button">Clear</button>';
      document.body.appendChild(bar);
      bar.querySelector('button').addEventListener('click', function () {
        if (!barTable) return;
        var head = barTable.closest('.dataTables_wrapper') || barTable;
        head.querySelectorAll('thead input[type=checkbox]:checked').forEach(function (c) { c.checked = false; c.dispatchEvent(new Event('change', { bubbles: true })); });
        barTable.querySelectorAll('tbody input[type=checkbox]:checked').forEach(function (c) { c.click(); });
        bulkCount(barTable);
      });
    }
    var nb = bar.querySelector('.oxy-bulk-n');
    if (n && nb.textContent !== String(n)) { nb.textContent = n; M.pop(nb); }
    bar.classList.toggle('on', n > 0);
  }
  document.addEventListener('change', function (e) {
    var c = e.target;
    if (!c.matches || !c.matches('input[type=checkbox]')) return;
    var w = c.closest('.dataTables_wrapper'), t = w ? w.querySelector('.dataTables_scrollBody table.gtable, table.gtable') : c.closest('table.gtable');
    if (t) setTimeout(function () { bulkCount(t); }, 0);
  });
  document.addEventListener('click', function (e) {     // pages that tick a row by clicking it (no change event)
    var t = e.target.closest && e.target.closest('table.gtable');
    if (t && e.target.closest('tbody')) setTimeout(function () { bulkCount(t); }, 0);
  });
  window.addEventListener('pageshow', function () { if (bar) bar.classList.remove('on'); });
})();
