/* Global Secondary Table (2026-11-14, Pankaj): the light table used inside
   modals and small cards — e.g. Sales Coordinator's invoice popup.

   Markup:  <div class="gtable2-wrap"><table class="gtable2"> … </table></div>
   • Rounded corners, light header, first column frozen (sticky) when the
     table scrolls sideways, header frozen when it scrolls down (app.css).
   • Sorting: click a header (again to reverse). Numbers, dd-mm-yyyy /
     "14 Nov 2026" dates and text each sort naturally. <th data-nosort> opts
     a column out. Rows with .gt2-empty (placeholder) never move.
   • Optional total row: put data-total="sum" (or "count") on the <th> of
     the columns to total; a <tfoot> row "Total" is added and kept current.
     data-total-label on the <table> changes the word.
   • Optional card-header search + count badge: .gt2-search / .gt2-count with
     data-for="<table id>" (2026-12-08).
   Tables filled by script call gt2Refresh(table) after filling, to redo the
   total and the sort arrows. Works without any per-page setup. */
(function () {
  function num(t) {
    var s = String(t == null ? '' : t).replace(/[₹,\s]/g, '');
    return /^-?\d+(\.\d+)?$/.test(s) ? parseFloat(s) : null;
  }
  var MON = { jan: 0, feb: 1, mar: 2, apr: 3, may: 4, jun: 5, jul: 6, aug: 7, sep: 8, oct: 9, nov: 10, dec: 11 };
  function date(t) {
    var s = String(t || '').trim(), m;
    if ((m = s.match(/^(\d{1,2})[-/](\d{1,2})[-/](\d{4})/))) return new Date(+m[3], +m[2] - 1, +m[1]).getTime();
    if ((m = s.match(/^(\d{4})-(\d{2})-(\d{2})/))) return new Date(+m[1], +m[2] - 1, +m[3]).getTime();
    if ((m = s.match(/^(\d{1,2})[ -]([A-Za-z]{3})[a-z]*[ ,-]+(\d{4})/)) && MON[m[2].toLowerCase()] !== undefined)
      return new Date(+m[3], MON[m[2].toLowerCase()], +m[1]).getTime();
    return null;
  }
  function cellText(td) {
    if (!td) return '';
    var sel = td.querySelector('select');
    if (sel) return sel.value;
    return td.getAttribute('data-order') != null ? td.getAttribute('data-order') : td.textContent.trim();
  }
  function rows(table) {
    var tb = table.tBodies[0];
    return tb ? Array.prototype.filter.call(tb.rows, function (r) { return !r.classList.contains('gt2-empty') && r.cells.length > 1; }) : [];
  }

  function sortBy(table, idx, dir) {
    var list = rows(table), tb = table.tBodies[0];
    if (!list.length) return;
    var vals = list.map(function (r) { return cellText(r.cells[idx]); });
    var kind = vals.every(function (v) { return v === '' || num(v) !== null; }) ? 'num'
             : vals.every(function (v) { return v === '' || date(v) !== null; }) ? 'date' : 'text';
    var key = function (v) { return kind === 'num' ? num(v) : kind === 'date' ? date(v) : v.toLowerCase(); };
    list.map(function (r, i) { return { r: r, k: key(vals[i]), i: i }; })
      .sort(function (a, b) {
        var ae = a.k === null || a.k === '', be = b.k === null || b.k === '';
        if (ae || be) return ae === be ? a.i - b.i : (ae ? 1 : -1);       // blanks last
        var c = kind === 'text' ? String(a.k).localeCompare(String(b.k), undefined, { numeric: true }) : a.k - b.k;
        return c ? c * dir : a.i - b.i;
      })
      .forEach(function (o) { tb.appendChild(o.r); });
  }

  function total(table) {
    var head = table.tHead && table.tHead.rows[0];
    if (!head) return;
    var ths = Array.prototype.slice.call(head.cells);
    var want = ths.map(function (th) { return th.getAttribute('data-total'); });
    var foot = table.tFoot;
    if (!want.some(Boolean)) { if (foot && foot.classList.contains('gt2-auto')) foot.remove(); return; }
    if (!foot) { foot = table.createTFoot(); foot.classList.add('gt2-auto'); }
    var list = rows(table);
    var tr = document.createElement('tr'); tr.className = 'gt2-total';
    ths.forEach(function (th, i) {
      var td = document.createElement('td');
      if (want[i] === 'sum') {
        var s = list.reduce(function (a, r) { var n = num(cellText(r.cells[i])); return a + (n || 0); }, 0);
        td.textContent = (Math.round(s * 100) / 100).toLocaleString('en-IN');
      } else if (want[i] === 'count') {
        td.textContent = (i === 0 ? (table.getAttribute('data-total-label') || 'Total') + ' ' : '') +
                         list.length.toLocaleString('en-IN');
      } else if (i === 0) {
        td.textContent = table.getAttribute('data-total-label') || 'Total';
      }
      tr.appendChild(td);
    });
    foot.innerHTML = ''; foot.appendChild(tr);
  }

  function refresh(table) {
    if (!table) return;
    if (table.dataset.gt2Sort) {
      var p = table.dataset.gt2Sort.split(':'); sortBy(table, +p[0], +p[1]);
    }
    total(table);
  }
  window.gt2Refresh = refresh;

  document.addEventListener('click', function (e) {
    var th = e.target.closest('table.gtable2 > thead th');
    if (!th || th.hasAttribute('data-nosort') || e.target.closest('input,select,button,a')) return;
    var table = th.closest('table'), idx = th.cellIndex;
    var prev = (table.dataset.gt2Sort || '').split(':');
    var dir = (+prev[0] === idx && prev[1] === '1') ? -1 : 1;
    table.dataset.gt2Sort = idx + ':' + dir;
    table.tHead.querySelectorAll('th').forEach(function (h) { h.removeAttribute('aria-sort'); });
    th.setAttribute('aria-sort', dir === 1 ? 'ascending' : 'descending');
    sortBy(table, idx, dir);
  });
  // Card-header search + yellow count badge (2026-12-08, Pankaj):
  //   <input type="search" class="gt2-search" data-for="<table id>">
  //   <span class="badge text-bg-warning gt2-count" data-for="<table id>">N</span>
  // The box hides rows that don't contain the text; the badge shows the rows left.
  function count(id) {
    var t = document.getElementById(id), n = 0;
    if (t) rows(t).forEach(function (r) { if (!r.hidden) n++; });
    document.querySelectorAll('.gt2-count[data-for="' + id + '"]').forEach(function (b) { b.textContent = n.toLocaleString('en-IN'); });
  }
  document.addEventListener('input', function (e) {
    var i = e.target;
    if (!i.classList || !i.classList.contains('gt2-search')) return;
    var id = i.getAttribute('data-for'), t = document.getElementById(id);
    if (!t) return;
    var q = i.value.trim().toLowerCase();
    rows(t).forEach(function (r) { r.hidden = !!q && r.textContent.toLowerCase().indexOf(q) === -1; });
    count(id);
  });
  // Plain tables become Global Tables (2026-12-14, Pankaj): a Bootstrap
  // <table class="table"> inside a card that no script turns into a DataTable
  // gets the gtable2 look and behaviour — one-line headers with sort arrows,
  // sticky header + frozen first column, sideways scroll. Left alone: tables
  // with form fields in the body (line-item editors), merged body cells
  // (rowspan / colspan diagrams), tables in modals or printable documents,
  // tables a page script refers to by id (it may start DataTables on it
  // later), and any table with data-no-gt. Long text cells are cut to one
  // line with the full text on hover, so rows stay one line high.
  var STRIP = ['table', 'table-hover', 'table-sm', 'table-striped', 'table-bordered', 'table-borderless', 'mb-0', 'small', 'align-middle'];
  function scriptText() {
    var t = '';
    document.querySelectorAll('script:not([src])').forEach(function (s) { t += s.textContent; });
    return t;
  }
  function upgradable(t, src) {
    if (t.matches('.gtable2, .gtable, .dataTable, [data-no-gt]')) return false;
    if (!t.closest('.card') || t.closest('.modal, .dataTables_wrapper, .doc, .print-area, .invoice, [data-no-gt]')) return false;
    var head = t.tHead;
    if (!head || head.rows.length !== 1 || head.rows[0].cells.length < 2 || !t.tBodies.length) return false;
    if (t.querySelector('tbody input:not([type=checkbox]):not([type=hidden]):not([type=radio]), tbody select, tbody textarea')) return false;
    if (t.querySelector('tbody td[rowspan]:not([rowspan="1"]), tbody td[colspan]:not([colspan="1"]):not(:only-child)')) return false;
    if (t.querySelector('thead th[rowspan]:not([rowspan="1"]), thead th[colspan]:not([colspan="1"])')) return false;
    // The table (or its body / a row in it) is named in the page's scripts —
    // they fill or start it themselves (row editors, DataTables): leave it.
    var ids = [t.id].concat(Array.prototype.map.call(t.querySelectorAll('[id]'), function (e) { return e.id; }));
    for (var k = 0; k < ids.length; k++) {
      if (!ids[k]) continue;
      var esc = ids[k].replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      if (new RegExp("#" + esc + "(?![\\w-])|['\"]" + esc + "['\"]").test(src)) return false;
    }
    return true;
  }
  function upgrade(root) {
    var src = scriptText();
    (root || document).querySelectorAll('table.table').forEach(function (t) {
      if (!upgradable(t, src)) return;
      STRIP.forEach(function (c) { t.classList.remove(c); });
      t.classList.add('gtable2', 'gt2-auto-up');
      if (t.tHead) t.tHead.classList.remove('table-light', 'table-dark', 'table-primary');
      t.tHead.rows[0].querySelectorAll('th').forEach(function (th) {
        if (!th.textContent.trim() || th.querySelector('input')) th.setAttribute('data-nosort', '');
      });
      var p = t.parentElement;
      if (p && p.classList.contains('table-responsive') && p.children.length === 1) {
        p.classList.remove('table-responsive'); p.classList.add('gtable2-wrap');
      } else if (!(p && p.classList.contains('gtable2-wrap'))) {
        var w = document.createElement('div'); w.className = 'gtable2-wrap';
        p.insertBefore(w, t); w.appendChild(t);
      }
      rows(t).forEach(function (r) {
        Array.prototype.forEach.call(r.cells, function (td) {
          if (td.children.length === 0 && td.textContent.trim().length > 60) {
            td.classList.add('gt2-clip'); if (!td.title) td.title = td.textContent.trim();
          }
        });
      });
      total(t);
    });
  }
  window.gt2Upgrade = upgrade;
  document.addEventListener('DOMContentLoaded', function () {
    document.querySelectorAll('table.gtable2').forEach(total);
    document.querySelectorAll('.gt2-count[data-for]').forEach(function (b) { count(b.getAttribute('data-for')); });
  });
  // After the page's own scripts (DataTables starts on DOMContentLoaded / ready).
  window.addEventListener('load', function () { setTimeout(function () { upgrade(document); }, 0); });
})();
