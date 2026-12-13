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
  var mq = window.matchMedia('(max-width: 1179.98px)');   // mobile view up to 1179px (2026-12-07, Pankaj; was 991), same as the top bar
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
    // Rows-per-page picker (the DataTables length menu):
    // its label wraps the option list, so name it "Page View" (2026-12-09, Pankaj).
    if (el.tagName === 'SELECT' && (el.closest('.dataTables_length, .dt-length, .gt-length, .pg-size') ||
        /_length$|pagesize|page_size|perpage|per_page/i.test((el.name || '') + ' ' + (el.id || '')))) return 'Page View';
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
    sheet.classList.toggle('oxs-menu', c.kind === 'menu');
    cur = c.kind === 'menu' ? menuSheet(c) : c.kind === 'filters' ? filterPanel(c.el, c) : c.kind === 'select' ? selectSheet(c.el) : c.kind === 'multi' ? multiSheet(c.el) : dateSheet(c.el);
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
      if (bar.__oxf || bar.hasAttribute('data-no-sheet')) return;
      if (!barFields(bar).length) {           // fields may still be building (Dashboard): look again before giving up
        if (!bar.__oxfWait) { bar.__oxfWait = setTimeout(function () { initBars(); if (!bar.__oxf) bar.classList.add('oxf-none'); }, 1200); }
        return;                               // .oxf-none = not folded: show its fields (app.css)
      }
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
  // ── "⋯" action list for card headers with many buttons (2026-12-06) ──
  function menuSheet(c) {
    var pick = null;
    var ul = document.createElement('ul'); ul.className = 'oxs-list oxs-acts';
    c.items.forEach(function (b, i) {
      var ic = b.querySelector('i.bi'), dis = b.disabled || b.classList.contains('disabled') || b.getAttribute('aria-disabled') === 'true';
      var label = (b.getAttribute('aria-label') || b.title || b.textContent || '').replace(/\s+/g, ' ').trim() || 'Action';
      var li = document.createElement('li');
      li.className = 'oxs-opt' + (dis ? ' dis' : ''); li.setAttribute('data-k', i);
      li.innerHTML = (ic ? '<i class="' + esc(ic.className.replace(/\bm[se]-\d\b/g, '')) + ' oxs-act-ic"></i>' : '') + '<span>' + esc(label) + '</span>';
      ul.appendChild(li);
    });
    body.appendChild(ul);
    ul.addEventListener('click', function (e) {
      var li = e.target.closest('.oxs-opt'); if (!li || li.classList.contains('dis')) return;
      pick = c.items[+li.getAttribute('data-k')]; close(true);
    });
    return { title: c.title || 'Actions', reset: function () {}, apply: function () { if (pick) pick.click(); } };
  }

  // ── Card headers on phones and tablets (option C, 2026-12-06, Pankaj) ──
  // Row 1: title (one line, … when long), count, icon-only buttons, Filters
  // last. Row 2: status tabs (full width). Row 3: the table's search box.
  // The header's own filters (date range, dropdowns) move into the Filters
  // sheet. Only roles are tagged here; app.css lays the rows out up to 1179px,
  // so wider screens (and a tablet turned sideways) keep the normal header.
  function snap(f) {
    var el = f.el;
    if (f.kind === 'multi') return Array.prototype.map.call(el.querySelectorAll('.ms-opt'), function (b) { return b.checked ? 1 : 0; }).join('');
    if (f.kind === 'check') return el.checked ? '1' : '0';
    if (f.kind === 'date') return el._dr ? (el._dr.single ? el._dr.single.value : el._dr.from.value + '|' + el._dr.to.value) : el.value;
    return el.value;
  }
  function fieldActive(f) {
    var el = f.el;
    if (f.kind === 'multi') { var all = el.querySelectorAll('.ms-opt'), on = el.querySelectorAll('.ms-opt:checked'); return on.length > 0 && on.length < all.length; }
    if (f.kind === 'check') return el.checked;
    if (f.kind === 'date') return !!snap(f).replace('|', '');
    if (f.kind === 'select') return el.selectedIndex > 0 && !!el.value;
    return !!(el.value || '').trim();
  }
  var H_FIELDS = '.ss-filter, .ms-filter, .dr-wrap, select:not(.ss-native), input[type=checkbox].form-check-input, input.form-control:not([type=hidden]):not([type=file]):not(.dr-input):not(.ms-search):not(.gtable-search-input)';
  function hdrFields(h) {
    var out = [];
    h.querySelectorAll(H_FIELDS).forEach(function (el) {
      if (el.closest('.dropdown-menu, .dataTables_length, .ms-filter .dropdown-menu, form[method="post" i], .nav, .modal') || el.closest('[data-no-sheet]')) return;
      if (el.matches('select') && el.closest('.ss-filter')) return;
      if (el.matches('input.form-control') && el.closest('.dr-wrap, .ss-filter, .ms-filter')) return;
      if (el.matches('input[type=checkbox]') && el.closest('.ms-filter, .dropdown-menu')) return;
      var f;
      if (el.classList.contains('ms-filter')) f = { kind: 'multi', el: el };
      else if (el.classList.contains('ss-filter')) { var s0 = el.querySelector('select'); if (!s0) return; f = { kind: 'select', el: s0, box: el }; }
      else if (el.classList.contains('dr-wrap')) { if (!el._dr) return; f = { kind: 'date', el: el }; }
      else if (el.tagName === 'SELECT') f = { kind: 'select', el: el };
      else if (el.type === 'checkbox') f = { kind: 'check', el: el, box: el.closest('.form-check') || el };
      else if (el.type === 'date') f = { kind: 'date', el: el };
      else f = { kind: 'text', el: el };
      f.box = f.box || el.closest('.dr-cell') || el;
      var lab = f.kind === 'multi' ? (el.getAttribute('data-label') || el.getAttribute('title') || (el.querySelector('[data-bs-toggle]') || {}).title || '') :
                f.kind === 'date' ? (el.getAttribute('title') || (el._dr && !el._dr.single ? 'Date range' : 'Date')) :
                f.kind === 'check' ? (((f.box.querySelector('label') || {}).textContent) || '') : '';
      // a single-select wrapped in .ss-filter takes its name from the <select> itself (its label / title) — 2026-12-09
      f.label = (lab || fieldTitle(f.kind === 'multi' || f.kind === 'date' ? (el.querySelector('input, button') || el) : (f.kind === 'select' ? f.el : el), f.kind === 'multi' ? 'Filter' : '')).replace(/\s+/g, ' ').trim();
      if (f.kind === 'multi' && (f.label === 'Select' || !f.label)) {
        var b0 = el.querySelector('[data-bs-toggle]'); f.label = ((b0 && b0.textContent) || 'Filter').replace(/\s+/g, ' ').replace(/^All\s+/i, '').trim();
      }
      out.push(f);
    });
    return out;
  }
  function hdrTitle(h) {
    var c = h.querySelector('.gt-hdr-left > :not(.gt-hdr-tools):not(.btn):not(input)');
    if (c && (c.textContent || '').trim() && !c.matches('.badge, .nav, form, .gt-hdr-tools')) return c;
    var all = h.querySelectorAll('strong, b, .fw-semibold, .fw-bold, h5, h6, .card-title, span');
    for (var i = 0; i < all.length; i++) {
      var e = all[i];
      if (!(e.textContent || '').trim() || e.closest('.btn, .badge, .nav, .gt-hdr-tools, .dropdown-menu, form, .ms-filter, .ss-filter, .dr-wrap, label, .form-check')) continue;
      return e;
    }
    return null;
  }
  function tag(el, cls, h) {
    if (!el) return;
    el.classList.add(cls);
    for (var p = el.parentElement; p && p !== h; p = p.parentElement) p.classList.add('mh-flat');
  }
  function mhHeader(h) {
    // data-hdr-keep only opts out of the laptop header tidy (filter-fields.js);
    // on phones and tablets those headers get this layout too (2026-12-06).
    if (h.closest('.modal') || h.hasAttribute('data-no-sheet')) return;
    var search = h.querySelectorAll('.gtable-search-input'), fields = hdrFields(h);
    if (!search.length && !fields.length && !h.querySelector('.nav')) return;
    var title = hdrTitle(h);
    if (!title) return;
    h.classList.add('mh');
    tag(title, 'mh-title', h);
    h.querySelectorAll('.gtable-count-badge, .gt-hdr-tools > .badge').forEach(function (b) { tag(b.closest('.dataTables_info') || b, 'mh-count', h); });
    search.forEach(function (i) { tag(i, 'mh-search', h); });
    h.querySelectorAll('.nav').forEach(function (n) { if (!n.closest('.dropdown-menu')) tag(n, 'mh-tabs', h); });
    fields.forEach(function (f) { tag(f.box, 'mh-field', h); });
    h.querySelectorAll('.btn').forEach(function (b) {
      if (b.classList.contains('mh-fbtn') || b.classList.contains('mh-more') || b.closest('.ms-filter, .ss-filter, .dr-wrap, .dropdown-menu, .nav, .mh-field, .modal')) return;
      tag(b, 'mh-btn', h);
      // every icon button becomes the same 34px square with its icon centred
      if (b.querySelector('i.bi')) {
        b.classList.add('mh-ic');
        if (!(b.textContent || '').trim()) return;
        if (!b.getAttribute('aria-label')) b.setAttribute('aria-label', (b.textContent || '').replace(/\s+/g, ' ').trim());
        if (!b.title) b.title = (b.textContent || '').replace(/\s+/g, ' ').trim();
      }
    });
    // Button order on phones / tablets (2026-12-06, Pankaj): selection
    // buttons, others, ⋯, Filters, Reset, Export, Add. The last Add (or,
    // with no Add, the last Export) is the solid blue button on the right.
    var btns = Array.prototype.slice.call(h.querySelectorAll('.mh-btn'));
    btns.forEach(function (b) {
      b.classList.remove('mh-k-bulk', 'mh-k-reset', 'mh-k-export', 'mh-k-add', 'mh-k-other', 'mh-prim', 'mh-sec');
      b.classList.add('mh-k-' + mhKind(b));
    });
    var shown = function (b) { return !b.matches('.d-none, [hidden], .hdr-hidden-submit, [style*="display: none"], [style*="display:none"]'); };
    var adds = btns.filter(function (b) { return b.classList.contains('mh-k-add') && shown(b); });
    var exps = btns.filter(function (b) { return b.classList.contains('mh-k-export') && shown(b); });
    var prim = adds.length ? adds[adds.length - 1] : exps[exps.length - 1];
    adds.concat(exps).forEach(function (b) { b.classList.add(b === prim ? 'mh-prim' : 'mh-sec'); });
    mhOver(h);
    var fb = h.querySelector(':scope > .mh-fbtn');
    if (!fields.length) { if (fb) fb.remove(); return; }
    if (!fb) {
      fb = document.createElement('button');
      fb.type = 'button'; fb.className = 'btn btn-sm mh-fbtn'; fb.title = 'Filters'; fb.setAttribute('aria-label', 'Filters');
      fb.innerHTML = '<i class="bi bi-funnel"></i><span class="mh-fn"></span>';
      fb.addEventListener('click', function () {
        var fs = hdrFields(h);
        if (fs.length) open({ kind: 'filters', el: h, anchor: h, fields: fs, after: function () { setTimeout(function () { mhCount(h); }, 50); } });
      });
      h.appendChild(fb);
    }
    mhCount(h);
  }
  function mhKind(b) {
    var txt = (b.textContent || '').replace(/\s+/g, ' ').trim().toLowerCase();
    var all = (txt + ' ' + (b.title || '') + ' ' + (b.getAttribute('aria-label') || '')).toLowerCase();
    if (b.matches('.hdr-reset, [data-hdr-auto-reset]') || b.querySelector('.bi-arrow-counterclockwise')) return 'reset';
    if (b.classList.contains('gt-bulk') || b.querySelector('.bi-trash, .bi-trash3, .bi-sliders') || /\(\s*\d+\s*\)/.test(txt)) return 'bulk';
    if (b.querySelector('.bi-download, .bi-file-earmark-arrow-down, .bi-file-earmark-excel, .bi-file-earmark-spreadsheet, .bi-box-arrow-down, .bi-cloud-download, .bi-filetype-csv, .bi-filetype-xlsx') || /\b(export|download)/.test(all)) return 'export';
    if (b.querySelector('.bi-plus, .bi-plus-lg, .bi-plus-circle, .bi-plus-square, .bi-upload, .bi-cloud-upload, .bi-person-plus') || /^(\+|add|new|create|upload|import)\b/.test(txt)) return 'add';
    return 'other';
  }
  // Phones: Reset and the blue button stay in row 1; with 2 or more other
  // buttons showing, those go behind "⋯" (under 576px only, app.css). Run
  // again when rows are ticked, since selection buttons appear then.
  function mhOver(h) {
    var vis = Array.prototype.filter.call(h.querySelectorAll('.mh-btn'), function (b) {
      return !b.matches('.d-none, [hidden], .gt-bulk-off, .mh-rs-off, .hdr-hidden-submit, [style*="display: none"], [style*="display:none"]') && !b.closest('.d-none, [hidden]');
    });
    var others = vis.filter(function (b) { return !b.matches('.mh-prim, .mh-k-reset, .btn-primary, .hdr-btn-primary'); });
    h.querySelectorAll('.mh-btn.mh-over').forEach(function (b) { if (others.indexOf(b) === -1 || others.length < 2) b.classList.remove('mh-over'); });
    if (others.length >= 2) others.forEach(function (b) { b.classList.add('mh-over'); });
    var more = h.querySelector(':scope > .mh-more');
    if (others.length >= 2) {
      if (!more) {
        more = document.createElement('button');
        more.type = 'button'; more.className = 'btn btn-sm mh-more'; more.title = 'More actions'; more.setAttribute('aria-label', 'More actions');
        more.innerHTML = '<i class="bi bi-three-dots"></i>';
        more.addEventListener('click', function () {
          var items = Array.prototype.slice.call(h.querySelectorAll('.mh-btn.mh-over'));
          if (items.length) open({ kind: 'menu', el: h, anchor: h, items: items, title: ((h.querySelector('.mh-title') || {}).textContent || 'Actions').replace(/\s+/g, ' ').trim() });
        });
        h.appendChild(more);
      }
    } else if (more) more.remove();
  }
  function mhCount(h) {
    var fs = hdrFields(h), n = fs.filter(fieldActive).length;
    // Reset shows only once a filter in this header is applied (2026-12-06).
    h.querySelectorAll('.mh-k-reset').forEach(function (b) { b.classList.toggle('mh-rs-off', !!fs.length && n === 0); });
    mhOver(h);
    var fb = h.querySelector(':scope > .mh-fbtn'); if (!fb) return;
    var s = fb.querySelector('.mh-fn');
    s.textContent = n ? String(n) : ''; fb.classList.toggle('on', n > 0);
  }
  function mhAll() { document.querySelectorAll('.card > .card-header, .card-header').forEach(mhHeader); }
  window.oxsHeaders = mhAll;
  var mhQ = 0;
  function mhSoon() { clearTimeout(mhQ); mhQ = setTimeout(mhAll, 120); }
  document.addEventListener('change', function (e) { var h = e.target.closest && e.target.closest('.card-header.mh'); if (h) setTimeout(function () { mhCount(h); }, 0); }, true);
  // a ticked row shows the selection buttons (Delete, Customise …)
  document.addEventListener('change', function (e) {
    var c = e.target.closest && e.target.matches && e.target.matches('input[type=checkbox]') && e.target.closest('.card');
    var h = c && c.querySelector('.card-header.mh');
    if (h) setTimeout(function () { mhOver(h); }, 60);
  });

  window.oxsInitBars = initBars;
  // Pages that rebuild their content after loading (the Dashboard swaps in a
  // fresh filter bar) get the new bar folded too (2026-12-06): watch for any
  // .filter-bar added later.
  function watchBars() {
    if (!window.MutationObserver || !document.body) return;
    var queued = false;
    new MutationObserver(function (muts) {
      for (var i = 0; i < muts.length; i++) {
        var nodes = muts[i].addedNodes;
        for (var j = 0; j < nodes.length; j++) {
          var n = nodes[j];
          if (n.nodeType === 1 && n.matches && !n.classList.contains('mh-fbtn') && !n.classList.contains('mh-more') &&
              (n.matches('.card-header, .gt-hdr-tools, .gtable-search-input, .dataTables_info, .ms-filter, .dr-wrap, .nav') ||
               (n.querySelector && n.querySelector('.card-header, .gt-hdr-tools, .gtable-search-input')))) mhSoon();
          if (!queued && n.nodeType === 1 && ((n.classList && n.classList.contains('filter-bar')) || (n.querySelector && n.querySelector('.filter-bar')))) {
            queued = true;
            setTimeout(function () { queued = false; initBars(); }, 50);
          }
        }
      }
    }).observe(document.body, { childList: true, subtree: true });
  }
  function start() {
    setTimeout(initBars, 0); watchBars(); mhSoon();
    // tables set up late (after data loads) get their header done too
    window.addEventListener('load', function () { [400, 1500, 3500, 7000].forEach(function (t) { setTimeout(mhAll, t); }); });
    document.addEventListener('shown.bs.tab', mhSoon);
    if (window.jQuery) window.jQuery(document).on('init.dt', mhSoon).on('draw.dt', function (e) {
      var c = e.target.closest && e.target.closest('.card'), h = c && c.querySelector('.card-header.mh');
      if (h) setTimeout(function () { mhOver(h); }, 60);
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();

  function filterPanel(bar, opts) {
    var hdr = !!(opts && opts.fields);                     // card-header filters (2026-12-06)
    var fields = hdr ? opts.fields : barFields(bar), sel = 0;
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
        if (hdr) {
          // Header filters apply on change: set every value first, then fire
          // change on each one that changed (a form that submits on change
          // then sends all the new values at once).
          var before = fields.map(snap);
          fields.forEach(function (f) { if (f.ed && f.kind !== 'date') f.ed.apply(); });
          fields.forEach(function (f, i) {
            if (f.kind === 'date') { if (f.ed) f.ed.apply(); return; }   // the date editor fires its own change
            if (snap(f) === before[i]) return;
            if (f.kind === 'multi') { var b = f.el.querySelector('.ms-opt'); if (b) fire(b); } else fire(f.el);
          });
          if (opts.after) opts.after();
          return;
        }
        fields.forEach(function (f) { if (f.ed) f.ed.apply(); });
        var form = bar.tagName === 'FORM' ? bar : bar.querySelector('form');
        var row = bar.querySelector('.filter-bar-row') || bar;
        var go = row.querySelector('.hdr-apply, button[type=submit], input[type=submit]');
        if (go) go.click(); else if (form) (form.requestSubmit ? form.requestSubmit() : form.submit());
      },
    };
  }

})();
