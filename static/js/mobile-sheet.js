/* Phone bottom sheet for dropdowns and dates (2026-12-05).
 *
 * On phone-width screens every value picker opens as a panel that slides up
 * from the bottom instead of the desktop dropdown / calendar:
 *   - normal <select>, the searchable selects (filter-fields.js .ss-filter)
 *     -> single choice with a tick
 *   - checkbox multi-select filters (.ms-filter) -> checkboxes on the right
 *   - dates: input[type=date] and the filter-fields date boxes (.dr-wrap)
 *     -> month calendar; From/To ranges get quick ranges + start/end days
 * Header: title, Apply, Reset, Close. Nothing changes until Apply. The panel
 * is at most 80% of the screen; when the list has to scroll a search box shows.
 * Computers (wider screens) keep the existing dropdowns untouched.
 * Opt out per field: data-no-sheet.
 */
(function () {
  'use strict';
  var mq = window.matchMedia('(max-width: 991.98px)');   // phones + tablets (2026-12-06, Pankaj: up to 991, same as the phone top bar)
  function active() { return mq.matches && !document.documentElement.hasAttribute('data-no-sheet'); }
  window.oxsActive = active;

  var MON = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
  var MON3 = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function iso(d) { return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()); }
  function parseIso(s) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s || '');
    return m ? new Date(+m[1], +m[2] - 1, +m[3]) : null;
  }
  function day0(d) { return new Date(d.getFullYear(), d.getMonth(), d.getDate()); }
  function same(a, b) { return a && b && a.getTime() === b.getTime(); }
  function nice(d) { return d ? pad(d.getDate()) + ' ' + MON3[d.getMonth()] + ' ' + d.getFullYear() : '—'; }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  function fire(el) {
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
  }

  // ── Which control was tapped ─────────────────────────────────────────────
  function resolve(t) {
    if (!t || !t.closest || t.closest('.oxs, .oxs-back')) return null;
    var w = t.closest('.ss-filter');
    if (w && t.closest('.ss-btn')) {
      var s = w.querySelector('select');
      return s && !s.disabled && !s.hasAttribute('data-no-sheet') ? { kind: 'select', el: s, anchor: w } : null;
    }
    w = t.closest('.ms-filter');
    if (w && t.closest('[data-bs-toggle="dropdown"]') && !w.hasAttribute('data-no-sheet')) return { kind: 'multi', el: w, anchor: w };
    w = t.closest('.dr-wrap');
    if (w && w._dr) {
      var icon = t.closest('.dr-icon'), box = w.querySelector('.dr-input');
      if (icon && box && box.value) return null;            // the × clears, as on a computer
      return { kind: 'date', el: w, anchor: w };
    }
    var sel = t.closest('select');
    if (sel && !sel.multiple && !sel.disabled && !(sel.size > 1) && !sel.hasAttribute('data-no-sheet')) return { kind: 'select', el: sel, anchor: sel };
    var di = t.closest('input[type=date]');
    if (di && !di.disabled && !di.readOnly && !di.hasAttribute('data-no-sheet')) return { kind: 'date', el: di, anchor: di };
    return null;
  }

  var touch = null, lastOpen = 0;
  document.addEventListener('touchstart', function (e) {
    if (!active() || e.touches.length !== 1) { touch = null; return; }
    var c = resolve(e.target);
    touch = c ? { c: c, x: e.touches[0].clientX, y: e.touches[0].clientY } : null;
  }, { capture: true, passive: true });
  document.addEventListener('touchend', function (e) {
    if (!touch || !active()) return;
    var p = e.changedTouches[0], c = touch.c;
    var moved = Math.abs(p.clientX - touch.x) > 10 || Math.abs(p.clientY - touch.y) > 10;
    touch = null;
    if (moved) return;
    e.preventDefault(); e.stopPropagation();               // no native picker, no desktop dropdown
    lastOpen = Date.now();
    open(c);
  }, { capture: true, passive: false });
  document.addEventListener('mousedown', function (e) {
    if (!active()) return;
    var c = resolve(e.target);
    if (c && (c.el.tagName === 'SELECT' || c.el.tagName === 'INPUT')) e.preventDefault();
  }, true);
  document.addEventListener('click', function (e) {
    if (!active()) return;
    var c = resolve(e.target);
    if (!c) return;
    e.preventDefault(); e.stopPropagation();
    if (Date.now() - lastOpen > 600) open(c);
  }, true);
  document.addEventListener('keydown', function (e) {
    if (!active() || cur || !(e.key === 'Enter' || e.key === ' ' || e.key === 'ArrowDown')) return;
    var c = resolve(e.target);
    if (c && c.kind !== 'multi') { e.preventDefault(); open(c); }
  }, true);

  // ── The sheet ────────────────────────────────────────────────────────────
  var back, sheet, titleEl, applyBtn, searchWrap, searchIn, metaEl, metaTxt, allBtn, body, cur = null, pushed = false;
  function build() {
    back = document.createElement('div');
    back.className = 'oxs-back';
    sheet = document.createElement('div');
    sheet.className = 'oxs';
    sheet.setAttribute('role', 'dialog');
    sheet.setAttribute('aria-modal', 'true');
    sheet.innerHTML =
      '<div class="oxs-grab"></div>' +
      '<div class="oxs-hd"><h3 class="oxs-title"></h3><div class="oxs-acts">' +
      '<button type="button" class="oxs-apply">Apply</button>' +
      '<button type="button" class="oxs-ic oxs-reset" aria-label="Reset" title="Reset"><i class="bi bi-arrow-counterclockwise"></i></button>' +
      '<button type="button" class="oxs-ic oxs-close" aria-label="Close" title="Close"><i class="bi bi-x-lg"></i></button>' +
      '</div></div>' +
      '<div class="oxs-search"><i class="bi bi-search"></i><input type="search" autocomplete="off" placeholder="Search"></div>' +
      '<div class="oxs-meta"><span></span><button type="button" class="oxs-all">Select all</button></div>' +
      '<div class="oxs-body"></div>';
    titleEl = sheet.querySelector('.oxs-title');
    applyBtn = sheet.querySelector('.oxs-apply');
    searchWrap = sheet.querySelector('.oxs-search');
    searchIn = searchWrap.querySelector('input');
    metaEl = sheet.querySelector('.oxs-meta');
    metaTxt = metaEl.querySelector('span');
    allBtn = metaEl.querySelector('.oxs-all');
    body = sheet.querySelector('.oxs-body');
    back.addEventListener('click', function () { close(false); });
    sheet.querySelector('.oxs-close').addEventListener('click', function () { close(false); });
    sheet.querySelector('.oxs-reset').addEventListener('click', function () { if (cur) cur.reset(); });
    applyBtn.addEventListener('click', function () { close(true); });
    searchIn.addEventListener('input', function () { if (cur && cur.filter) cur.filter(searchIn.value.trim().toLowerCase()); });
    allBtn.addEventListener('click', function () { if (cur && cur.all) cur.all(); });
    // Swipe the panel down to close.
    var y0 = null, dy = 0;
    sheet.addEventListener('touchstart', function (e) {
      if (!e.target.closest('.oxs-grab, .oxs-hd') || e.target.closest('button')) { y0 = null; return; }
      y0 = e.touches[0].clientY; dy = 0; sheet.style.transition = 'none';
    }, { passive: true });
    sheet.addEventListener('touchmove', function (e) {
      if (y0 == null) return;
      dy = Math.max(0, e.touches[0].clientY - y0);
      sheet.style.transform = 'translateY(' + dy + 'px)';
    }, { passive: true });
    sheet.addEventListener('touchend', function () {
      if (y0 == null) return;
      y0 = null; sheet.style.transition = ''; sheet.style.transform = '';
      if (dy > 90) close(false);
    });
    window.addEventListener('popstate', function () {
      if (!pushed) return;
      pushed = false;
      if (cur) close(false, true);
    });
  }

  function fieldTitle(el, fallback) {
    var t = '';
    if (el.id) { var l = document.querySelector('label[for="' + el.id + '"]'); if (l) t = l.textContent; }
    if (!t) { var lab = el.closest('label'); if (lab) t = lab.textContent; }
    if (!t) {
      var box = el.closest('.mb-1, .mb-2, .mb-3, .col, [class*="col-"], .form-group, .filter-bar-row > div');
      var l2 = box && box.querySelector('label, .form-label');
      if (l2 && !l2.contains(el)) t = l2.textContent;
    }
    t = t || el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('data-label') || fallback || '';
    t = t.replace(/\*/g, '').replace(/\s*[:—].*$/, '').replace(/\s+/g, ' ').trim();
    return t || 'Select';
  }

  function open(c) {
    if (!sheet) build();
    if (cur) close(false);
    var host = c.anchor.closest('.modal.show') || document.body;   // a modal keeps focus inside itself
    host.appendChild(back); host.appendChild(sheet);
    searchIn.value = ''; searchWrap.hidden = true; metaEl.hidden = true; allBtn.hidden = true;
    body.innerHTML = ''; body.className = 'oxs-body'; body.onclick = null;
    applyBtn.textContent = 'Apply';
    sheet.classList.toggle('oxs-tall', c.kind === 'filters');
    cur = c.kind === 'filters' ? filterPanel(c.el) : c.kind === 'select' ? selectSheet(c.el) : c.kind === 'multi' ? multiSheet(c.el) : dateSheet(c.el);
    titleEl.textContent = cur.title;
    document.documentElement.classList.add('oxs-open');
    requestAnimationFrame(function () {
      back.classList.add('show'); sheet.classList.add('show');
      // Search box only when the list has to scroll.
      if (cur && cur.searchable && body.scrollHeight > body.clientHeight + 2) {
        searchWrap.hidden = false;
        searchIn.placeholder = 'Search ' + cur.title.toLowerCase();
      }
      if (cur && cur.scrollTo) cur.scrollTo();
    });
    try { history.pushState({ oxs: 1 }, ''); pushed = true; } catch (e) { pushed = false; }
  }

  function close(apply, fromPop) {
    var c = cur;
    if (!c) return;
    cur = null;
    back.classList.remove('show'); sheet.classList.remove('show');
    document.documentElement.classList.remove('oxs-open');
    setTimeout(function () {
      if (!sheet.classList.contains('show')) { if (back.parentNode) back.parentNode.removeChild(back); if (sheet.parentNode) sheet.parentNode.removeChild(sheet); }
    }, 250);
    var run = function () { if (apply) c.apply(); };
    if (pushed && !fromPop) {
      // Drop the history entry first; a form that submits on Apply must not be
      // undone by a later history.back().
      pushed = false;
      var done = false;
      var once = function () { if (done) return; done = true; window.removeEventListener('popstate', once); run(); };
      window.addEventListener('popstate', once);
      history.back();
      setTimeout(once, 400);
    } else run();
  }

  // Ticked options first (as they were when the panel opened), then the rest.
  function selFirst(items) {
    var on = items.filter(function (x) { return x.on; }), off = items.filter(function (x) { return !x.on; });
    if (on.length && off.length) on[on.length - 1].sep = true;
    return on.concat(off);
  }

  function markText(text, q) {
    if (!q) return esc(text);
    var i = text.toLowerCase().indexOf(q);
    if (i < 0) return esc(text);
    return esc(text.slice(0, i)) + '<mark>' + esc(text.slice(i, i + q.length)) + '</mark>' + esc(text.slice(i + q.length));
  }

  // ── Single choice (select) ───────────────────────────────────────────────
  function selectSheet(sel) {
    var opts = [], pick = sel.selectedIndex;
    Array.prototype.forEach.call(sel.options, function (o, i) {
      if (o.hidden || o.style.display === 'none') return;
      var g = o.parentNode && o.parentNode.tagName === 'OPTGROUP' ? o.parentNode.label : '';
      opts.push({ i: i, text: (o.text || '').trim() || '—', dis: o.disabled, group: g });
    });
    var blank = -1;
    for (var k = 0; k < sel.options.length; k++) { if (sel.options[k].value === '') { blank = k; break; } }
    var dflt = blank >= 0 ? blank : (function () {
      for (var j = 0; j < sel.options.length; j++) if (sel.options[j].defaultSelected) return j;
      return 0;
    })();
    var ul = document.createElement('ul');
    ul.className = 'oxs-list';
    body.appendChild(ul);
    function render(q) {
      var h = '', lastG = null, shown = 0;
      opts.forEach(function (o) {
        if (q && o.text.toLowerCase().indexOf(q) < 0) return;
        if (o.group && o.group !== lastG) { h += '<li class="oxs-grp">' + esc(o.group) + '</li>'; lastG = o.group; }
        shown++;
        h += '<li class="oxs-opt' + (o.i === pick ? ' sel' : '') + (o.dis ? ' dis' : '') + '" data-i="' + o.i + '"><span>' + markText(o.text, q) + '</span>' +
          (o.i === pick ? '<i class="bi bi-check-lg oxs-tick"></i>' : '') + '</li>';
      });
      ul.innerHTML = h || '<li class="oxs-empty">No match</li>';
      if (q) { metaEl.hidden = false; metaTxt.textContent = shown + ' of ' + opts.length; } else metaEl.hidden = true;
    }
    ul.addEventListener('click', function (e) {
      var li = e.target.closest('.oxs-opt');
      if (!li || li.classList.contains('dis')) return;
      pick = +li.getAttribute('data-i');
      render(searchIn.value.trim().toLowerCase());
    });
    render('');
    return {
      title: fieldTitle(sel, sel.options[0] && /^(all|select|--)/i.test(sel.options[0].text) ? sel.options[0].text.replace(/^(all|select)\s+/i, '').replace(/-/g, '') : ''),
      searchable: true,
      filter: render,
      scrollTo: function () { var s = ul.querySelector('.sel'); if (s) s.scrollIntoView({ block: 'center' }); },
      reset: function () { pick = dflt; render(searchIn.value.trim().toLowerCase()); },
      apply: function () {
        if (pick === sel.selectedIndex || pick < 0) return;
        sel.selectedIndex = pick;
        fire(sel);
      },
    };
  }

  // ── Several choices (.ms-filter) ─────────────────────────────────────────
  function multiSheet(wrap) {
    var menu = wrap.querySelector('.dropdown-menu') || document.querySelector('.dropdown-menu.show');
    var boxes = Array.prototype.slice.call(menu.querySelectorAll('.ms-opt'));
    var items = boxes.map(function (b) {
      var row = b.closest('.form-check, label, li') || b.parentNode;
      var t = (row.textContent || b.value).replace(/\s+/g, ' ').trim();
      return { b: b, text: t, on: b.checked };
    });
    items = selFirst(items);
    var ul = document.createElement('ul');
    ul.className = 'oxs-list';
    body.appendChild(ul);
    metaEl.hidden = false; allBtn.hidden = false;
    function count() { return items.filter(function (x) { return x.on; }).length; }
    function head() {
      var n = count();
      metaTxt.textContent = n ? n + ' selected' : 'None selected';
      allBtn.textContent = n === items.length ? 'Clear all' : 'Select all';
      applyBtn.textContent = n ? 'Apply (' + n + ')' : 'Apply';
    }
    function render(q) {
      var h = '';
      items.forEach(function (x, i) {
        if (q && x.text.toLowerCase().indexOf(q) < 0) return;
        var m = /^(.*?)\s*\(([\d,]+)\)$/.exec(x.text);         // "Noida WH (4,210)": count next to the name
        var label = m ? markText(m[1], q) + ' <span class="oxs-n">(' + m[2] + ')</span>' : markText(x.text, q);
        h += '<li class="oxs-opt' + (x.sep && !q ? ' sep' : '') + '" data-i="' + i + '"><span>' + label + '</span><span class="oxs-cb' + (x.on ? ' on' : '') + '"></span></li>';
      });
      ul.innerHTML = h || '<li class="oxs-empty">No match</li>';
      head();
    }
    ul.addEventListener('click', function (e) {
      var li = e.target.closest('.oxs-opt');
      if (!li) return;
      var x = items[+li.getAttribute('data-i')];
      x.on = !x.on;
      li.querySelector('.oxs-cb').classList.toggle('on', x.on);
      head();
    });
    render('');
    var lab = wrap.querySelector('.ms-label');
    var title = wrap.getAttribute('data-label') || (lab && (lab.getAttribute('data-ph') || lab.getAttribute('data-all')) || '').replace(/^all\s+/i, '').trim();
    return {
      title: title || fieldTitle(wrap.querySelector('[data-bs-toggle]') || wrap, ''),
      searchable: true,
      filter: render,
      all: function () { var on = count() !== items.length; items.forEach(function (x) { x.on = on; }); render(searchIn.value.trim().toLowerCase()); },
      reset: function () { items.forEach(function (x) { x.on = false; }); render(searchIn.value.trim().toLowerCase()); },
      apply: function () {
        var changed = null;
        items.forEach(function (x) { if (x.b.checked !== x.on) { x.b.checked = x.on; changed = changed || x.b; } });
        if (changed) changed.dispatchEvent(new Event('change', { bubbles: true }));   // one sync, one reload
      },
    };
  }

  // ── Dates ────────────────────────────────────────────────────────────────
  function dateSheet(el, host) {
    host = host || body;
    var dr = el._dr, range = !!(dr && dr.from), input = dr ? (dr.single || dr.from) : el;
    var today = day0(new Date());
    var min = parseIso(input.getAttribute('min')), max = parseIso(input.getAttribute('max'));
    var a = range ? parseIso(dr.from.value) : parseIso(input.value);
    var b = range ? parseIso(dr.to.value) : null;
    if (range && !a && b) a = b;
    var view = new Date((a || today).getFullYear(), (a || today).getMonth(), 1);
    var picking = false;          // range: start tapped, waiting for the end
    var years = false;            // month / year chooser shown instead of days
    host.classList.add('oxs-date');

    function add(d, n) { return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n); }
    var quick = range ? [
      ['Today', function () { return [today, today]; }],
      ['Yesterday', function () { var y = add(today, -1); return [y, y]; }],
      ['Last 7 days', function () { return [add(today, -6), today]; }],
      ['Last 30 days', function () { return [add(today, -29), today]; }],
      ['This month', function () { return [new Date(today.getFullYear(), today.getMonth(), 1), today]; }],
      ['Last month', function () { return [new Date(today.getFullYear(), today.getMonth() - 1, 1), new Date(today.getFullYear(), today.getMonth(), 0)]; }],
    ] : [
      ['Today', function () { return [today]; }],
      ['Yesterday', function () { return [add(today, -1)]; }],
    ];
    function ok(d) { return (!min || d >= min) && (!max || d <= max); }
    function render() {
      var h = '<div class="oxs-qc">';
      quick.forEach(function (q, i) {
        var r = q[1](), on = range ? (same(a, r[0]) && same(b || a, r[1])) : same(a, r[0]);
        h += '<button type="button" class="oxs-q' + (on ? ' on' : '') + '" data-q="' + i + '">' + q[0] + '</button>';
      });
      h += '</div><div class="oxs-mh"><button type="button" class="oxs-my">' + (years ? view.getFullYear() : MON[view.getMonth()] + ' ' + view.getFullYear()) +
        ' <i class="bi bi-chevron-' + (years ? 'up' : 'down') + '"></i></button><span class="oxs-nv">' +
        '<button type="button" class="oxs-prev" aria-label="Previous"><i class="bi bi-chevron-left"></i></button>' +
        '<button type="button" class="oxs-next" aria-label="Next"><i class="bi bi-chevron-right"></i></button></span></div>';
      if (years) {
        h += '<div class="oxs-months">';
        for (var m = 0; m < 12; m++) h += '<button type="button" class="oxs-mo' + (m === view.getMonth() ? ' on' : '') + '" data-m="' + m + '">' + MON3[m] + '</button>';
        h += '</div>';
      } else {
        h += '<div class="oxs-cal">';
        ['M', 'T', 'W', 'T', 'F', 'S', 'S'].forEach(function (w) { h += '<div class="oxs-w">' + w + '</div>'; });
        var first = (view.getDay() + 6) % 7, start = add(view, -first);
        for (var i = 0; i < 42; i++) {
          var d = add(start, i), out = d.getMonth() !== view.getMonth();
          if (i === 35 && out) break;
          var cls = 'oxs-d' + (out ? ' out' : '') + (ok(d) ? '' : ' dis') + (same(d, today) ? ' today' : '');
          var lo = a, hi = range ? (b || a) : a;
          if (lo && hi && hi < lo) { var t = lo; lo = hi; hi = t; }
          if (same(d, lo) || same(d, hi)) cls += ' sel';
          if (range && lo && hi && !same(lo, hi)) {
            if (same(d, lo)) cls += ' rs'; else if (same(d, hi)) cls += ' re'; else if (d > lo && d < hi) cls += ' in';
          }
          h += '<button type="button" class="' + cls + '" data-d="' + iso(d) + '"><span>' + d.getDate() + '</span></button>';
        }
        h += '</div>';
      }
      if (range) {
        var lo2 = a, hi2 = b || (picking ? null : a);
        h += '<div class="oxs-sum"><span>From <b>' + nice(lo2) + '</b></span><span>To <b>' + nice(hi2) + '</b></span></div>';
      }
      host.innerHTML = h;
    }
    host.onclick = function (e) {
      var t = e.target.closest('button');
      if (!t) return;
      if (t.hasAttribute('data-q')) {
        var r = quick[+t.getAttribute('data-q')][1]();
        a = r[0]; b = range ? r[1] : null; picking = false;
        view = new Date(a.getFullYear(), a.getMonth(), 1); years = false;
      } else if (t.classList.contains('oxs-my')) years = !years;
      else if (t.classList.contains('oxs-prev')) view = years ? new Date(view.getFullYear() - 1, view.getMonth(), 1) : new Date(view.getFullYear(), view.getMonth() - 1, 1);
      else if (t.classList.contains('oxs-next')) view = years ? new Date(view.getFullYear() + 1, view.getMonth(), 1) : new Date(view.getFullYear(), view.getMonth() + 1, 1);
      else if (t.hasAttribute('data-m')) { view = new Date(view.getFullYear(), +t.getAttribute('data-m'), 1); years = false; }
      else if (t.hasAttribute('data-d')) {
        if (t.classList.contains('dis')) return;
        var d = parseIso(t.getAttribute('data-d'));
        if (!range) a = d;
        else if (!picking || !a) { a = d; b = null; picking = true; }
        else { if (d < a) { b = a; a = d; } else b = d; picking = false; }
        if (d.getMonth() !== view.getMonth()) view = new Date(d.getFullYear(), d.getMonth(), 1);
      } else return;
      render();
    };
    render();
    var title = fieldTitle(dr ? el : input, range ? 'Date range' : 'Date');
    return {
      title: title,
      render: function () { host.classList.add('oxs-date'); render(); },
      has: function () { return !!a; },
      reset: function () { a = null; b = null; picking = false; view = new Date(today.getFullYear(), today.getMonth(), 1); years = false; render(); },
      apply: function () {
        if (range) {
          var f = a ? iso(a) : '', t = a ? iso(b || a) : '';
          if (f === dr.from.value && t === dr.to.value) return;
          dr.from.value = f; dr.to.value = t;
          fire(dr.from); fire(dr.to);
        } else {
          var v = a ? iso(a) : '';
          if (v === input.value) return;
          input.value = v;
          fire(input);
        }
      },
    };
  }
  // ── Phone filter bar → "Filters" button + All Filters panel (2026-12-05) ──
  // On phones a page filter bar (.filter-bar) folds into one line: "Filters"
  // on the left; "Filters Applied" + reset on the right only when the page is
  // filtered. "Filters" opens a tall panel: filter names on the left (dot =
  // has a value), the chosen filter's list / calendar / box on the right.
  // Apply fills the real fields and submits the form once.
  function barFields(bar) {
    var row = bar.querySelector('.filter-bar-row') || bar, out = [];
    row.querySelectorAll('.hf, .filter-bar-check, .form-check').forEach(function (h) {
      if (h.closest('.dropdown-menu, .d-none, [hidden]') || h.parentNode.closest('.hf, .filter-bar-check')) return;
      var lab = h.querySelector(':scope > .hf-label'), f = null;
      if (h.classList.contains('ms-filter')) f = { kind: 'multi', el: h };
      else if (h.classList.contains('ss-filter')) f = { kind: 'select', el: h.querySelector('select') };
      else if (h.classList.contains('dr-wrap')) f = h._dr ? { kind: 'date', el: h } : null;
      else if (h.classList.contains('hf')) {
        var c = h.querySelector('select, input:not([type=hidden])');
        if (!c) return;
        f = c.tagName === 'SELECT' ? { kind: 'select', el: c } : c.type === 'date' ? { kind: 'date', el: c } : c.type === 'checkbox' ? { kind: 'check', el: c } : { kind: 'text', el: c };
      } else {
        var cb = h.querySelector('input[type=checkbox]');
        if (!cb || cb.closest('.ms-filter, .dropdown-menu')) return;
        f = { kind: 'check', el: cb };
        lab = h.querySelector('label') || h;
      }
      if (!f || !f.el) return;
      f.label = ((lab && lab.textContent) || fieldTitle(f.el, '')).replace(/\s+/g, ' ').trim();
      out.push(f);
    });
    return out;
  }
  // "Filters Applied" = the page's filters differ from how it looked when you
  // arrived (a page may add its own defaults on arrival, e.g. your entities).
  function norm(qs) {
    var q = new URLSearchParams(qs), a = [];
    q.forEach(function (v, k) { if (v.trim() && !/^(page|per_page|sort|order|dir|tab)$/.test(k)) a.push(k + '=' + v.trim()); });
    return a.sort().join('&');
  }
  function barApplied(bar) {
    var key = 'oxf:' + location.pathname, now = norm(location.search), base = null;
    var ref = '';
    try { ref = document.referrer ? new URL(document.referrer).pathname : ''; } catch (e) {}
    try {
      if (ref !== location.pathname || sessionStorage.getItem(key) === null) sessionStorage.setItem(key, now);
      base = sessionStorage.getItem(key);
    } catch (e) { base = null; }
    return base === null ? !!now : now !== base;
  }
  function barReset(bar) {
    var row = bar.querySelector('.filter-bar-row') || bar;
    return Array.prototype.filter.call(row.querySelectorAll('a, button'), function (b) {
      return !b.closest('.ms-filter, .ss-filter, .dropdown-menu, .dr-wrap') && (b.classList.contains('hdr-reset') || /reset|clear/i.test((b.title || '') + ' ' + (b.getAttribute('aria-label') || '') + ' ' + b.textContent) || b.querySelector('.bi-arrow-counterclockwise, .bi-arrow-clockwise'));
    })[0];
  }
  function initBars() {
    document.querySelectorAll('.filter-bar').forEach(function (bar) {
      if (bar.__oxf || bar.hasAttribute('data-no-sheet') || !barFields(bar).length) return;
      bar.__oxf = true;
      bar.classList.add('oxf');
      var top = document.createElement('div');
      top.className = 'oxf-bar';
      var applied = barApplied(bar);
      top.innerHTML = '<button type="button" class="oxf-open"><i class="bi bi-funnel"></i> Filters</button>' +
        (applied ? '<span class="oxf-right"><span class="oxf-on">Filters Applied</span>' +
          '<button type="button" class="oxf-reset" aria-label="Reset filters" title="Reset filters"><i class="bi bi-arrow-counterclockwise"></i></button></span>' : '');
      bar.insertBefore(top, bar.firstChild);
      top.querySelector('.oxf-open').addEventListener('click', function () { open({ kind: 'filters', el: bar, anchor: bar }); });
      var rb = top.querySelector('.oxf-reset');
      if (rb) rb.addEventListener('click', function () {
        var r = barReset(bar);
        if (r) r.click();
        else { var form = bar.tagName === 'FORM' ? bar : bar.querySelector('form'); location.href = (form && form.getAttribute('action')) || location.pathname; }
      });
    });
  }
  window.oxsInitBars = initBars;
  // Pages that rebuild their content after loading (the Dashboard swaps in a
  // fresh filter bar) get the new bar folded too (2026-12-06): watch for any
  // .filter-bar added later.
  function watchBars() {
    if (!window.MutationObserver || !document.body) return;
    var queued = false;
    new MutationObserver(function (muts) {
      if (queued) return;
      for (var i = 0; i < muts.length; i++) {
        var nodes = muts[i].addedNodes;
        for (var j = 0; j < nodes.length; j++) {
          var n = nodes[j];
          if (n.nodeType === 1 && ((n.classList && n.classList.contains('filter-bar')) || (n.querySelector && n.querySelector('.filter-bar')))) {
            queued = true;
            setTimeout(function () { queued = false; initBars(); }, 50);
            return;
          }
        }
      }
    }).observe(document.body, { childList: true, subtree: true });
  }
  function start() { setTimeout(initBars, 0); watchBars(); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();

  function filterPanel(bar) {
    var fields = barFields(bar), sel = 0;
    body.classList.add('oxs-fp');
    body.innerHTML = '<ul class="oxf-nav"></ul><div class="oxf-pane"></div>';
    var nav = body.querySelector('.oxf-nav'), pane = body.querySelector('.oxf-pane');
    fields.forEach(function (f) { f.ed = null; });

    function textEd(f) {
      var v = f.el.value;
      return {
        has: function () { return !!v.trim(); },
        render: function () {
          pane.innerHTML = '<div class="oxf-h">' + esc(f.label) + '</div><div class="oxf-text"><input type="' + (f.el.type === 'number' ? 'number' : 'search') + '" autocomplete="off"></div>';
          var i = pane.querySelector('input'); i.value = v; i.placeholder = f.el.placeholder || f.label;
          i.addEventListener('input', function () { v = i.value; dots(); });
        },
        reset: function () { v = ''; },
        apply: function () { f.el.value = v; },
      };
    }
    function checkEd(f) {
      var v = f.el.checked;
      return {
        has: function () { return v; },
        render: function () {
          pane.innerHTML = '<div class="oxf-h">' + esc(f.label) + '</div><ul class="oxs-list"><li class="oxs-opt"><span>' + esc(f.label) + '</span><span class="oxs-cb' + (v ? ' on' : '') + '"></span></li></ul>';
          pane.querySelector('.oxs-opt').addEventListener('click', function () { v = !v; this.querySelector('.oxs-cb').classList.toggle('on', v); dots(); });
        },
        reset: function () { v = false; },
        apply: function () { f.el.checked = v; },
      };
    }
    function listEd(f, multi) {
      var items;
      if (multi) {
        var menu = f.el.querySelector('.dropdown-menu');
        items = Array.prototype.map.call(menu ? menu.querySelectorAll('.ms-opt') : [], function (b) {
          var row = b.closest('.form-check, label, li') || b.parentNode;
          return { b: b, text: (row.textContent || b.value).replace(/\s+/g, ' ').trim(), on: b.checked };
        });
        items = selFirst(items);
      } else {
        items = [];
        Array.prototype.forEach.call(f.el.options, function (o, i) {
          if (o.hidden || o.style.display === 'none') return;
          items.push({ i: i, text: (o.text || '').trim() || '—', on: i === f.el.selectedIndex, blank: o.value === '' });
        });
      }
      var q = '';
      function cnt() { return items.filter(function (x) { return x.on; }).length; }
      function list() {
        var h = '';
        items.forEach(function (x, k) {
          if (q && x.text.toLowerCase().indexOf(q) < 0) return;
          var m = multi && /^(.*?)\s*\(([\d,]+)\)$/.exec(x.text);
          var label = m ? markText(m[1], q) + ' <span class="oxs-n">(' + m[2] + ')</span>' : markText(x.text, q);
          h += '<li class="oxs-opt' + (!multi && x.on ? ' sel' : '') + (x.sep && !q ? ' sep' : '') + '" data-k="' + k + '"><span>' + label + '</span>' +
            (multi ? '<span class="oxs-cb' + (x.on ? ' on' : '') + '"></span>' : (x.on ? '<i class="bi bi-check-lg oxs-tick"></i>' : '')) + '</li>';
        });
        return h || '<li class="oxs-empty">No match</li>';
      }
      return {
        has: function () { return multi ? cnt() > 0 : items.some(function (x) { return x.on && !x.blank && x.i !== 0; }); },
        render: function () {
          pane.innerHTML = '<div class="oxf-h">' + esc(f.label) + '</div>' +
            '<div class="oxs-search oxf-search" hidden><i class="bi bi-search"></i><input type="search" autocomplete="off" placeholder="Search ' + esc(f.label.toLowerCase()) + '"></div>' +
            (multi ? '<div class="oxf-meta"><span></span><button type="button" class="oxs-all"></button></div>' : '') +
            '<ul class="oxs-list oxf-list">' + list() + '</ul>';
          var ul = pane.querySelector('.oxf-list'), sw = pane.querySelector('.oxf-search'), si = sw.querySelector('input');
          var meta = pane.querySelector('.oxf-meta');
          function head() {
            if (!meta) return;
            var n = cnt();
            meta.querySelector('span').textContent = n ? n + ' selected' : 'None selected';
            meta.querySelector('button').textContent = n === items.length ? 'Clear all' : 'Select all';
          }
          head();
          if (q || pane.scrollHeight > pane.clientHeight + 2 || items.length > 10) { sw.hidden = false; si.value = q; }
          si.addEventListener('input', function () { q = si.value.trim().toLowerCase(); ul.innerHTML = list(); });
          if (meta) meta.querySelector('button').addEventListener('click', function () {
            var on = cnt() !== items.length; items.forEach(function (x) { x.on = on; }); ul.innerHTML = list(); head(); dots();
          });
          ul.addEventListener('click', function (e) {
            var li = e.target.closest('.oxs-opt'); if (!li) return;
            var x = items[+li.getAttribute('data-k')];
            if (multi) x.on = !x.on; else items.forEach(function (y) { y.on = y === x; });
            ul.innerHTML = list(); head(); dots();
          });
        },
        reset: function () {
          q = '';
          if (multi) items.forEach(function (x) { x.on = false; });
          else { var b = items.filter(function (x) { return x.blank; })[0] || items[0]; items.forEach(function (x) { x.on = x === b; }); }
        },
        apply: function () {
          if (multi) {
            // Set the boxes and the hidden value quietly: a page that submits on
            // every change must not submit before the other filters are filled in.
            items.forEach(function (x) { x.b.checked = x.on; });
            var nm = f.el.getAttribute('data-ms'), hid = nm && document.getElementById('ms_val_' + nm);
            if (hid) hid.value = items.filter(function (x) { return x.on; }).map(function (x) { return x.b.value; }).join(',');
          } else {
            var p = items.filter(function (x) { return x.on; })[0];
            if (p && p.i !== f.el.selectedIndex) f.el.selectedIndex = p.i;
          }
        },
      };
    }
    function dateEd(f) {
      var holder = document.createElement('div');
      var d = null;
      return {
        has: function () { return d ? d.has() : !!(f.el._dr ? (f.el._dr.single || f.el._dr.from).value : f.el.value); },
        render: function () {
          pane.innerHTML = '<div class="oxf-h">' + esc(f.label) + '</div>';
          pane.appendChild(holder);
          if (!d) { d = dateSheet(f.el, holder); var oc = holder.onclick; holder.onclick = function (e) { oc(e); dots(); }; }
          else d.render();
        },
        reset: function () { if (!d) { d = dateSheet(f.el, holder); var oc = holder.onclick; holder.onclick = function (e) { oc(e); dots(); }; } d.reset(); },
        apply: function () { if (d) d.apply(); },
      };
    }
    function ed(f) {
      if (!f.ed) f.ed = f.kind === 'text' ? textEd(f) : f.kind === 'check' ? checkEd(f) : f.kind === 'date' ? dateEd(f) : listEd(f, f.kind === 'multi');
      return f.ed;
    }
    function dots() {
      nav.querySelectorAll('li').forEach(function (li, i) { li.classList.toggle('has', ed(fields[i]).has()); });
    }
    function show(i) {
      sel = i;
      nav.querySelectorAll('li').forEach(function (li, k) { li.classList.toggle('on', k === i); });
      pane.scrollTop = 0;
      ed(fields[i]).render();
    }
    nav.innerHTML = fields.map(function (f, i) { return '<li data-i="' + i + '"><span>' + esc(f.label) + '</span></li>'; }).join('');
    nav.addEventListener('click', function (e) { var li = e.target.closest('li'); if (li) show(+li.getAttribute('data-i')); });
    dots();
    show(0);
    return {
      title: 'All Filters',
      reset: function () { fields.forEach(function (f) { ed(f).reset(); }); show(sel); dots(); },
      apply: function () {
        fields.forEach(function (f) { if (f.ed) f.ed.apply(); });
        var form = bar.tagName === 'FORM' ? bar : bar.querySelector('form');
        var row = bar.querySelector('.filter-bar-row') || bar;
        var go = row.querySelector('.hdr-apply, button[type=submit], input[type=submit]');
        if (go) go.click(); else if (form) (form.requestSubmit ? form.requestSubmit() : form.submit());
      },
    };
  }

})();
