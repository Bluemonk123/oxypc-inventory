/* Stacked groups (2026-12-14, Pankaj): the Alerts and Overdue & Pending panels
   show their rows in groups (a small heading + count per group). A group with
   several rows is a stack of cards (the newest in front, two peeking behind,
   like phone notifications); a click or Enter fans that group out into the
   normal list, each row gliding from the stack to its place. A group with one
   row is a single card that works straight away. Reopening the panel stacks
   every group again.

   window.oxyStackGroups(container, itemSelector, groupOf)
       groupOf(row) -> { key, label }   rows keep their order; groups appear in
       the order of their first row.
   window.oxyStack(container, itemSelector)   - one group, no heading.
   window.oxyStackReset(container)            - call when the panel closes. */
(function () {
  var PEEK = 2;                    // cards visible behind the front one
  var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  function cards(wrap) { return Array.prototype.slice.call(wrap.querySelectorAll(':scope > .stk-card')); }
  function openKeys(container) { return container._stkOpenKeys || (container._stkOpenKeys = {}); }

  function collapse(wrap, label) {
    var list = cards(wrap);
    wrap.classList.add('stk-collapsed'); wrap.classList.remove('stk-open');
    list.forEach(function (c, i) {
      c.classList.toggle('stk-back', i > 0 && i <= PEEK);
      c.classList.toggle('stk-hidden', i > PEEK);
      c.style.setProperty('--stk-i', String(i));
      c.setAttribute('tabindex', '-1');
      c.setAttribute('aria-hidden', i > 0 ? 'true' : 'false');
    });
    wrap.setAttribute('role', 'button'); wrap.setAttribute('tabindex', '0');
    wrap.setAttribute('aria-expanded', 'false');
    wrap.setAttribute('aria-label', 'Show all ' + list.length + (label ? ' ' + label : ''));
    var more = wrap.querySelector(':scope > .stk-more');
    if (more) more.textContent = 'Show all ' + list.length;
  }

  function expand(wrap) {
    if (!wrap.classList.contains('stk-collapsed')) return;
    var list = cards(wrap);
    var before = list.map(function (c) { return c.getBoundingClientRect(); });
    var last = before[Math.min(PEEK, list.length - 1)];
    wrap.classList.remove('stk-collapsed'); wrap.classList.add('stk-open');
    wrap.removeAttribute('role'); wrap.removeAttribute('tabindex'); wrap.removeAttribute('aria-label');
    wrap.setAttribute('aria-expanded', 'true');
    list.forEach(function (c) {
      c.classList.remove('stk-back', 'stk-hidden');
      c.removeAttribute('tabindex'); c.removeAttribute('aria-hidden');
    });
    if (wrap._stkContainer) openKeys(wrap._stkContainer)[wrap._stkKey] = true;
    if (reduce || !list[0].animate) return;
    list.forEach(function (c, i) {
      var to = c.getBoundingClientRect();
      var from = i <= PEEK ? before[i] : last;          // rows that were hidden rise from the back of the stack
      var dy = from.top - to.top, sx = from.width / (to.width || 1);
      var fromOpacity = i === 0 ? 1 : (i <= PEEK ? 0.85 : 0);
      c.animate([
        { transform: 'translateY(' + dy + 'px) scale(' + sx + ', ' + (i === 0 ? 1 : 0.92) + ')', opacity: fromOpacity },
        { transform: 'none', opacity: 1 }
      ], { duration: 380, delay: Math.min(i, 8) * 28, easing: 'cubic-bezier(.2, .9, .25, 1.05)', fill: 'backwards' });
    });
  }

  // rows -> one stack (2+ rows) or one card (1 row), placed before `beforeNode`
  function build(container, rows, key, label, beforeNode) {
    var wrap = document.createElement('div');
    wrap.className = 'stk';
    wrap._stkContainer = container; wrap._stkKey = key;
    container.insertBefore(wrap, beforeNode || null);
    rows.forEach(function (r) { r.classList.add('stk-card'); wrap.appendChild(r); });
    if (rows.length < 2) { wrap.classList.add('stk-single'); return; }
    var more = document.createElement('div');
    more.className = 'stk-more'; more.setAttribute('aria-hidden', 'true');
    wrap.appendChild(more);
    if (openKeys(container)[key]) { wrap.classList.add('stk-open'); return; }   // already fanned out while open
    collapse(wrap, label);
    // capture phase: while stacked, a click only fans the stack out (no link, no alert opens)
    wrap.addEventListener('click', function (e) {
      if (!wrap.classList.contains('stk-collapsed')) return;
      e.preventDefault(); e.stopPropagation(); expand(wrap);
    }, true);
    wrap.addEventListener('keydown', function (e) {
      if (wrap.classList.contains('stk-collapsed') && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); expand(wrap); }
    });
  }

  window.oxyStackGroups = function (container, itemSelector, groupOf) {
    if (!container) return;
    var rows = Array.prototype.slice.call(container.querySelectorAll(':scope > ' + itemSelector));
    if (!rows.length) return;
    var order = [], groups = {};
    rows.forEach(function (r) {
      var g = groupOf(r) || { key: '_', label: '' };
      if (!groups[g.key]) { groups[g.key] = { label: g.label, rows: [] }; order.push(g.key); }
      groups[g.key].rows.push(r);
    });
    var anchor = document.createComment('stk');          // rows move into stacks, so mark the spot
    container.insertBefore(anchor, rows[0]);
    container.classList.add('stk-grouped');
    order.forEach(function (k) {
      var g = groups[k];
      var head = document.createElement('div');
      head.className = 'stk-ghead';
      var name = document.createElement('span'); name.textContent = g.label;
      var n = document.createElement('span'); n.className = 'stk-gcount'; n.textContent = String(g.rows.length);
      head.appendChild(name); head.appendChild(n);
      container.insertBefore(head, anchor);
      build(container, g.rows, k, g.label, anchor);
    });
    container.removeChild(anchor);
  };

  window.oxyStack = function (container, itemSelector) {
    if (!container) return;
    var rows = Array.prototype.slice.call(container.querySelectorAll(':scope > ' + itemSelector));
    if (rows.length < 2) return;                          // one row: nothing to stack
    build(container, rows, '_', '', rows[0]);
  };

  window.oxyStackReset = function (container) { if (container) container._stkOpenKeys = {}; };
})();

/* Group card (2026-12-14, Pankaj): the shared card used by the Overdue &
   Pending and Alerts panels. A card shows one kind of item (icon, label, a
   one-line hint, a count) with up to two cards peeking behind when it holds
   several. A tap opens its rows underneath, gliding out of the stack; a second
   tap folds them. Only one card is open at a time in a panel: opening one
   folds the others (accordion).

   window.oxyGroupCard({
     key, label, hint, count, tone ('danger'|'warning'|'info'|'success'), icon,
     state,          // object: keys open while the panel is open (kept across repaints)
     rows,           // array of {title, sub, href, right, attrs}  - or -
     load,           // function(done) -> done({rows, more, allHref, allText}) for rows fetched on open
     allHref, allText
   }) -> element */
(function () {
  var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  function el(tag, cls, txt) { var e = document.createElement(tag); if (cls) e.className = cls; if (txt != null) e.textContent = txt; return e; }

  function fan(list) {
    if (reduce) return;
    Array.prototype.forEach.call(list.children, function (r, i) {
      if (!r.animate) return;
      var dy = -(r.offsetTop + r.offsetHeight * 0.6);
      r.animate([{ transform: 'translateY(' + dy + 'px) scale(.94)', opacity: 0 }, { transform: 'none', opacity: 1 }],
                { duration: 340, delay: Math.min(i, 8) * 35, easing: 'cubic-bezier(.2, .9, .25, 1.05)', fill: 'backwards' });
    });
  }

  function fill(list, o, d) {
    list.textContent = '';
    var rows = (d && d.rows) || [];
    rows.forEach(function (r) {
      var a = el(r.href ? 'a' : 'button', 'rgrp-row');
      if (r.href) a.href = r.href; else a.type = 'button';
      Object.keys(r.attrs || {}).forEach(function (k) { a.setAttribute(k, r.attrs[k]); });
      var t = el('span', 'rgrp-txt'); t.appendChild(el('span', 'rgrp-title', r.title));
      if (r.sub) { var s = el('span', 'rgrp-sub', r.sub); s.title = r.sub; t.appendChild(s); }
      a.appendChild(t);
      if (r.right) a.appendChild(el('span', 'rgrp-right', r.right));
      else a.appendChild(el('i', 'bi bi-chevron-right'));
      list.appendChild(a);
    });
    var allHref = (d && d.allHref) || o.allHref;
    if (allHref) {
      var all = el('a', 'rgrp-all'); all.href = allHref;
      all.textContent = (d && d.more ? '+' + d.more + ' more · ' : '') + ((d && d.allText) || o.allText || 'Open the page');
      all.appendChild(el('i', 'bi bi-arrow-right ms-1'));
      list.appendChild(all);
    }
    if (!rows.length && !(d && d.more)) list.insertBefore(el('div', 'rgrp-loading', 'Open the page to see them.'), list.firstChild);
    list._loaded = true;
  }

  function setOpen(g, open, instant) {
    var o = g._o, card = g._card, list = g._list;
    g.classList.toggle('rgrp-open', open); card.setAttribute('aria-expanded', open ? 'true' : 'false');
    list.hidden = !open;
    if (!open) { if (o.state) delete o.state[o.key]; return; }
    if (o.state) o.state[o.key] = true;
    // one open card per panel: fold the others
    if (g.parentNode) Array.prototype.forEach.call(g.parentNode.querySelectorAll(':scope > .rgrp.rgrp-open'), function (x) { if (x !== g) setOpen(x, false); });
    if (list._loaded) { if (!instant) fan(list); return; }
    if (o.rows) { fill(list, o, { rows: o.rows }); if (!instant) fan(list); return; }
    list.textContent = ''; list.appendChild(el('div', 'rgrp-loading', 'Loading…'));
    o.load(function (d) {
      if (!d) { list.textContent = ''; list.appendChild(el('div', 'rgrp-loading text-danger', 'Could not load. Try again.')); return; }
      fill(list, o, d); if (!instant && g.classList.contains('rgrp-open')) fan(list);
    });
  }

  window.oxyGroupCard = function (o) {
    var g = el('div', 'rgrp t-' + (o.tone || 'info'));
    var peeks = Math.min(2, Math.max(0, (o.count || 1) - 1));
    g.style.setProperty('--rg-peeks', String(peeks));
    var card = el('button', 'rem-item rem-card'); card.type = 'button';
    card.setAttribute('aria-expanded', 'false');
    card.title = (o.count || 1) > 1 ? 'Show these ' + o.count : 'Show it';
    var ic = el('span', 'rem-ic t-' + (o.tone || 'info')); ic.appendChild(el('i', 'bi ' + (o.icon || 'bi-bell'))); card.appendChild(ic);
    var tx = el('span', 'rem-txt'); tx.appendChild(el('span', 'rem-label', o.label));
    if (o.hint) { var h = el('span', 'rem-hint', o.hint); h.title = o.hint; tx.appendChild(h); }
    card.appendChild(tx);
    card.appendChild(el('span', 'rem-n t-' + (o.tone || 'info'), String(o.count || 1)));
    card.appendChild(el('i', 'bi bi-chevron-down rgrp-chev'));
    g.appendChild(card);
    for (var i = 1; i <= peeks; i++) { var pk = el('span', 'rgrp-peek'); pk.style.setProperty('--rg-i', String(i)); g.appendChild(pk); }
    var list = el('div', 'rgrp-list'); list.hidden = true; g.appendChild(list);
    g._o = o; g._card = card; g._list = list;
    card.addEventListener('click', function () { setOpen(g, !g.classList.contains('rgrp-open')); });
    if (o.state && o.state[o.key]) setTimeout(function () { setOpen(g, true, true); }, 0);
    return g;
  };
})();
