/* Splits a long printed document into real A4 sheets (2026-12-15, Pankaj).
 *
 * A page marked data-paginate is cut into 794 x 1123 px sheets (A4 at 96 dpi):
 *  - the first sheet keeps the header; later sheets repeat only the table head;
 *  - each sheet gets its own background graphics (top / bottom waves);
 *  - elements marked data-keep-last (Payment Terms box, signature, declaration)
 *    and the table's totals row go on the LAST sheet, pushed to its bottom.
 * Screen, Print and Download PDF all use the same sheets, so what you see is
 * what prints. Runs once on load; a page that already fits is left alone.
 */
(function () {
  'use strict';
  var H = 1123;

  function sheetLike(src) {
    var s = document.createElement('div');
    s.className = src.className + ' sheet-cont';
    s.removeAttribute('data-paginate');
    src.querySelectorAll(':scope > .deco').forEach(function (d) { s.appendChild(d.cloneNode(true)); });
    return s;
  }

  function paginate(page) {
    page.style.height = 'auto';
    var fitsOne = page.scrollHeight <= H;
    page.style.height = '';
    if (fitsOne) { page.classList.add('sheet'); return; }
    var table = page.querySelector('table[data-rows]');
    if (!table) return;
    var tbody = table.tBodies[0], rows = Array.prototype.slice.call(tbody.rows);
    var tfoot = table.tFoot;
    var keep = Array.prototype.slice.call(page.querySelectorAll(':scope > [data-keep-last]'));
    // Take the "last sheet" parts out while the rows are laid out.
    keep.forEach(function (k) { k.remove(); });
    if (tfoot) tfoot.remove();
    rows.forEach(function (r) { r.remove(); });

    var sheets = [page], cur = page, curBody = tbody, wrap = table.parentNode;
    function fits() { cur.style.height = 'auto'; var ok = cur.scrollHeight <= H; cur.style.height = ''; return ok; }
    function newSheet() {
      var s = sheetLike(page);
      var w = wrap.cloneNode(false);
      var t = table.cloneNode(false);
      t.appendChild(table.tHead.cloneNode(true));
      var b = document.createElement('tbody'); t.appendChild(b);
      w.appendChild(t); s.appendChild(w);
      w.style.paddingTop = '40px';
      cur.after(s); cur = s; curBody = b; sheets.push(s);
    }
    rows.forEach(function (r) {
      curBody.appendChild(r);
      if (!fits() && curBody.rows.length > 1) { r.remove(); newSheet(); curBody.appendChild(r); }
    });
    // Totals row + the bottom parts on the last sheet; a new sheet if they don't fit.
    function addTail(sheet, body) {
      if (tfoot) body.parentNode.appendChild(tfoot);
      keep.forEach(function (k) { sheet.appendChild(k); });
    }
    addTail(cur, curBody);
    if (!fits()) {
      if (tfoot) tfoot.remove();
      keep.forEach(function (k) { k.remove(); });
      // Move the last few rows along with the tail, so the tail never sits alone.
      var moved = [];
      while (curBody.rows.length > 1 && moved.length < 3) { var last = curBody.rows[curBody.rows.length - 1]; last.remove(); moved.unshift(last); }
      newSheet(); moved.forEach(function (r) { curBody.appendChild(r); }); addTail(cur, curBody);
    }
    sheets.forEach(function (s, i) {
      s.classList.add('sheet');
      var n = document.createElement('div');
      n.className = 'sheet-no'; n.textContent = 'Page ' + (i + 1) + ' of ' + sheets.length;
      s.appendChild(n);
    });
  }

  function run() {
    document.querySelectorAll('.page[data-paginate]').forEach(paginate);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', run); else run();
})();
