/* Global Table behavior — one call layers the standard OxyPC heavy-table UX
 * onto a server-side DataTables instance:
 *
 *   1. Headers stay on a single line; DataTables' own autoWidth then sizes
 *      each column around that (plus clamped body content) instead of
 *      wrapping headers and squashing the grid.
 *   2. Horizontal scroll (scrollX) with the first column frozen via CSS
 *      position:sticky — see .gtable-scroll-wrap in app.css. No FixedColumns
 *      plugin needed: DataTables' own scrollX split (cloned header table +
 *      body table, kept in sync) already gives sticky positioning something
 *      to stick to in both halves. If the first column is a checkbox
 *      (auto-detected), the second column freezes too — a lone frozen
 *      checkbox does nothing to keep the row identifiable while scrolled,
 *      so its neighbor (usually the Tag Number) comes along with it. The
 *      second column's stick offset is measured from the real rendered
 *      width of column 1, not assumed, since that varies per table.
 *   3. Table fills the card at 100% width; scrollX takes over once real
 *      column widths exceed that instead of squashing them.
 *   4. Page length defaults to 12 (matches the site-wide DataTables default
 *      already set in base.html — restated here so this module works even
 *      if that default ever changes).
 *   5. Any cell at or over 32 characters of plain text (no markup — badges, links,
 *      and buttons are left alone) gets wrapped to 2 lines with the full
 *      value in a native title= tooltip — cheap at any row count, unlike a
 *      Bootstrap Tooltip instance per cell. Applies to every column by
 *      default; opts.clampColumns restricts it to specific columns instead.
 *   6. Table-top toolbar, left side: "Page view" (length) dropdown + a
 *      warning-badge filtered-row-count, then (optional, caller-added via a
 *      dom override) entity/category breakdown badges right after the count.
 *      Right side: search/scan box + pagination, then (optional, same
 *      mechanism) any buttons or checkboxes this table needs in its own
 *      toolbar — e.g. Cosmetic Received's admin-only Assign button and its
 *      Failed-from-Final-QC filter checkbox, prepended into .dataTables_filter.
 *      14px default text size (down from the 16px browser default); the
 *      last (Action) column is always centered, and the first column
 *      centers too but ONLY when it's a checkbox (.gtable-checkbox-first,
 *      set below from the rendered first body cell) — a real first column
 *      (a name, a tag number, ...) stays left-aligned. See app.css.
 *   7. Optional scan-to-select: hijacks DataTables' own search box (so
 *      "Scan or Search" is one field, not two) and wires the existing
 *      initScanSelect / initTagScanAutocheck helpers from
 *      tag-scan-autocheck.js onto it.
 *   8. Cross-browser by construction, not by browser-specific CSS: the
 *      frozen-column sticky header (point 2) relies only on standard
 *      position:sticky plus border-collapse:separate (already forced by
 *      DataTables' own bootstrap5 CSS on table.dataTable) — both work
 *      identically in Chrome, Edge, Safari, and Firefox, so no vendor
 *      prefixes or per-browser overrides exist or should be added here.
 *      The one real cross-browser failure mode found in production
 *      (2026-09-03) wasn't a rendering gap at all: this file is cache-
 *      busted via base.html's ?v={{ ASSET_VERSION }} stamp, and that
 *      stamp is computed in templates_config.py's _VERSIONED_ASSETS list
 *      — editing this file without also touching one of the other listed
 *      assets used to leave the stamp unchanged, so a browser that had
 *      already cached an older copy kept running it indefinitely (seen
 *      as the sticky header working in one browser but not another,
 *      both on the same deployed HEAD). global-table.js is now itself
 *      one of the files that stamp is derived from — see
 *      templates_config.py and tests/test_asset_version_cache_busting.py
 *      — so any future edit here always reaches every browser on next
 *      load. Keep it there if this file is ever renamed or split.
 *   9. Button labels never wrap to a 2nd line, icon or no icon — enforced
 *      in app.css, not here: `.gtable tbody td:last-child` (the Action
 *      column) inherits white-space:nowrap down onto every button inside
 *      it, and `.gtable-top .btn, .gtable-top button` covers the table-top
 *      toolbar (Assign, the admin bulk-Assign button, any caller-injected
 *      control prepended into .dataTables_filter) the same way — both
 *      areas are flex-wrap rows a narrow viewport can otherwise shrink a
 *      button below its own label's width. The caller-authored card-header
 *      convention below is a different piece of markup (outside what
 *      initGlobalTable touches) — give its own buttons a `text-nowrap`
 *      class if they're ever long enough to be at risk.
 *  10. Frozen-column sticky header always wins, even over DataTables' own
 *      CSS: its bootstrap5 stylesheet sets `position: relative` on every
 *      sortable header cell (for its sort-arrow icon), specificity 0,2,4
 *      — enough to silently beat the first-frozen-column rule's 0,2,2 and
 *      break the freeze on any table whose column 1 is actually sortable
 *      (every table except a checkbox-first one, where DataTables applies
 *      "sorting_disabled" instead, a class that vendor rule doesn't
 *      target). Found 2026-09-03, reported as "sticky header works with 2
 *      frozen columns but not 1" — never a browser thing, the 2nd-column
 *      rule only survived by coincidence (its extra
 *      [data-freeze-cols="2"] attribute selector happens to out-rank the
 *      same vendor rule). Both frozen-column rules in app.css now carry
 *      `!important` so neither depends on out-specificity-ing a
 *      third-party stylesheet.
 *  11. Pagination: chevron icons (bi-chevron-left/right) replace the
 *      "Previous"/"Next" text (language.paginate), and a custom pager
 *      ($.fn.dataTable.ext.pager.gtable_numbers, pagingType:
 *      'gtable_numbers', registered once at load below) replaces
 *      DataTables' own page-number pattern: only 2 pages show at either
 *      end before the ellipsis (down from DataTables' default of 5), and
 *      away from both ends only the current page shows, alone between two
 *      ellipses — no "current-1/current+1" neighbors. Not a tweak to
 *      DataTables' own numbers_length: that single setting drives the
 *      edge-page count and the middle-window size together, and the only
 *      value giving edge-count 2 (numbers_length=4) has a real gap —
 *      landing exactly on page 3 of a large table falls in DataTables'
 *      own "near start" branch, whose window doesn't include page 3, so
 *      the active page is never highlighted at all. The custom pager
 *      switches to the "current alone" pattern based on where the current
 *      page actually falls relative to the edge window, not a fixed
 *      threshold, so every page (including page 3) always renders
 *      correctly highlighted.
 *  12. Optional header select-all checkbox (opts.selectAll), safe against
 *      scrollX's own DOM surgery: when opts.freeze is on, DataTables
 *      relocates <thead> into a separate .dataTables_scrollHead table so it
 *      can render outside the scrolling body — the header checkbox the user
 *      actually sees and clicks now lives outside tableSelector's own
 *      subtree. A listener delegated from tableSelector itself (the
 *      instinctive thing to write) never sees that click; this module always
 *      delegates from dt.table().container() instead, which wraps both the
 *      relocated head and the body. Found 2026-09-07 on Devices' select-all
 *      (was delegated from '#devicesTable', silently dead the moment this
 *      module's scrollX shipped) — folded in here so no future page can
 *      reintroduce it by hand.
 *
 * Convention (not enforced here — the title text and any buttons/filters are
 * page-specific, so this is markup the caller writes, not something
 * initGlobalTable can inject): wrap the table in a plain Bootstrap card and
 * give it a
 * `card-header bg-transparent d-flex justify-content-between align-items-center`
 * with an icon + title on the left (e.g. "All Tags Inventory") and, only if
 * this table has action buttons and/or filter controls of its own, those on
 * the right — action buttons (e.g. Devices' Delete Selected/Customise/
 * Upload Tags/Export CSV, same header shape as
 * templates/cosmetic/received.html's "Devices in {{ stage_label }}" bar) OR
 * filter controls (e.g. L1/L2's whole Search/CPU/RAM/Hard Drive/Lot/PNA/
 * Failed-from-Final-QC bar, or QC's single Failed-from-Final-QC checkbox —
 * both server-rendered directly rather than JS-injected into
 * .dataTables_filter, moved there 2026-09-03 for exactly this reason) OR
 * both together. Never a plain count badge here — the table-top toolbar's
 * own row-count badge (point 6 above) already covers that; a repeated
 * number in the header adds nothing. Every page adopting the Global Table
 * module should follow this.
 *
 * Every plain DataTables option (ajax, columns, order, drawCallback, ...)
 * still passes straight through via dtOptions — this only supplies shared
 * defaults and never overwrites a caller's own columnDefs/drawCallback.
 *
 *   tableSelector      - e.g. '#devicesTable'
 *   dtOptions          - DataTables options; overrides the defaults below
 *                        (a caller-supplied `dom` or `language` fully/partly
 *                        replaces the corresponding default — see $.extend).
 *   opts.clampColumns  - column indices to restrict the >32-character
 *                        clamp+tooltip to (default: every column).
 *   opts.clampLength   - character threshold before a cell clamps+tooltips
 *   opts.clamp         - false: no clamping at all (very large DOM tables)
 *                        (default: 32).
 *   opts.freeze        - pass false to opt out of scrollX + the frozen
 *                        first column (default: on).
 *   opts.scan          - { inputId, selection, checkboxSelector, onChange, placeholder }
 *                        if given, wires scan-to-select onto the table's own
 *                        search box. `selection` is the caller's Set of
 *                        selected row values (server-side tables only keep
 *                        the current page in the DOM, so selection state
 *                        has to live outside it) and `onChange` is called
 *                        after the Set changes, to refresh count badges.
 *   opts.selectAll     - { headerSelector, rowSelector, onChange, resetOnDraw, scope }
 *                        if given, wires a header "select all" checkbox onto
 *                        row checkboxes (see point 12 above). headerSelector/
 *                        rowSelector are jQuery selectors (e.g.
 *                        '#cosmeticSelectAll', '.cosmeticRowCheck'); onChange
 *                        fires after any header or row toggle, for count/
 *                        button-state updates; resetOnDraw (default false —
 *                        matches pre-existing per-page behavior) unchecks the
 *                        header on every redraw, for tables where a fresh
 *                        page/sort should never look like "all selected" by
 *                        accident. scope (default 'page') controls how wide
 *                        "all" reaches: 'page' checks only the rows on the
 *                        currently-displayed page (the simple "check what I
 *                        can see" pattern); 'search' checks every row
 *                        matching the current search/filter across every
 *                        page (rows({search:'applied'})) — use this when the
 *                        page's own search box needs to drive selection (a
 *                        plain 'page' scope leaves rows past page 1 of a
 *                        search result looking un-selectable, which reads as
 *                        a bug). Neither scope is a fit for select-all-
 *                        matching-NO-filter-at-all-across-every-page-of-the-
 *                        UNFILTERED-table semantics (e.g. Devices' own
 *                        barcode-fetch select-all, which selects rows never
 *                        even paged into the DOM) — that stays hand-rolled,
 *                        but must still delegate from dt.table().container(),
 *                        never tableSelector, for the same reason as point 12.
 *
 * Returns the DataTables API instance.
 */

/* Boot hold release (2026-12-13, Pankaj: "elements first load for desktop then
   rearrange for mobile"). base.html adds html.gt-boot before the first paint;
   app.css then holds back card tables (only their first 12 rows take space)
   and, on phones, fades card bodies and header buttons until they are set up.
   Pages start their tables in jQuery ready handlers, so the class comes off
   once all of those have run (this handler is registered first, its timeout
   runs after theirs), with window load and a 5 s timer as backstops. */
(function () {
  var done = false;
  function release() { if (done) return; done = true; document.documentElement.classList.remove('gt-boot'); }
  function later() { setTimeout(function () { setTimeout(release, 0); }, 0); }
  if (window.jQuery) window.jQuery(later); else document.addEventListener('DOMContentLoaded', later);
  window.addEventListener('load', function () { setTimeout(release, 50); });
  setTimeout(release, 5000);
})();


// Custom page-number pattern (2026-09-03), registered once at load: near
// either end shows only the first/last 2 pages before the ellipsis (down
// from DataTables' own default of 5), and away from both ends shows just
// the current page between two ellipses — no "current-1 / current+1"
// neighbors. Not achievable by tuning DataTables' built-in
// $.fn.dataTable.ext.pager.numbers_length alone: that single value drives
// both the edge-page count AND the middle window size together, and the
// only setting that gives edge-count 2 (numbers_length=4) also has a real
// gap — landing exactly on page 3 of a large table falls in DataTables'
// own "near start" branch, whose window ([1,2]) doesn't include page 3, so
// the active page is never highlighted at all. This custom pager avoids
// that by switching to the "current page alone" pattern as soon as the
// current page falls outside the 2-page edge window, instead of at a
// fixed page-index threshold.
$.fn.dataTable.ext.pager.gtable_numbers = function (page, pages) {
  var LEADING = 2;
  var nums;
  if (pages <= LEADING + 2) {
    // Small enough that ellipsis wouldn't save anything — show every page.
    nums = [];
    for (var i = 0; i < pages; i++) nums.push(i);
  } else if (page < LEADING) {
    nums = [];
    for (var j = 0; j < LEADING; j++) nums.push(j);
    nums.push('ellipsis');
    nums.push(pages - 1);
  } else if (page >= pages - LEADING) {
    nums = [0, 'ellipsis'];
    for (var k = pages - LEADING; k < pages; k++) nums.push(k);
  } else {
    nums = [0, 'ellipsis', page, 'ellipsis', pages - 1];
  }
  nums.DT_el = 'span';
  return ['previous', nums, 'next'];
};

// Default "no data" illustration — inline SVG (no static asset to go
// missing, no extra HTTP request) at max-height:200px. Used automatically by
// every initGlobalTable table's empty state (see GTABLE_EMPTY_HTML below),
// so no page has to hand-author its own "no rows" placeholder <tr> ever
// again. A hand-authored placeholder row is exactly what caused the
// "DataTables warning: table id=... - Incorrect column count" class of bug
// (found 2026-09-23 on Ready to Sale's As-Is Lot table): a single <td
// colspan> row sitting in the table's initial HTML looks fine to the eye,
// but DataTables' own columnDefs (targets: [7], [8,9,10,11], ...) index into
// it as if it were a full data row and crash the moment the table actually
// has zero rows. DataTables' *own* built-in empty-table rendering (this
// file's language.emptyTable, inserted after init, never part of the
// columnDefs-indexed initial parse) has no such failure mode — so the fix
// isn't just this one table, it's never hand-authoring that row again.
// An empty, open crate (nothing to show) + a magnifying glass looking it
// over, with a couple of floating sparkles for a little life — same spirit
// as a typical "no results" illustration, built as flat shapes so it stays
// legible at 200px and themes cleanly (every fill/stroke is a CSS var with a
// light-mode-safe fallback, so it doesn't go invisible in dark mode).
var GTABLE_EMPTY_SVG =
  '<svg viewBox="0 0 200 160" width="180" height="144" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
    '<ellipse cx="100" cy="122" rx="72" ry="14" fill="var(--bs-tertiary-bg, #f1f3f5)"/>' +
    // Sparkles
    '<path d="M36 34 L39 42 L47 45 L39 48 L36 56 L33 48 L25 45 L33 42 Z" fill="var(--bs-warning, #ffc107)" opacity="0.8"/>' +
    '<path d="M164 78 L166 84 L172 86 L166 88 L164 94 L162 88 L156 86 L162 84 Z" fill="var(--bs-warning, #ffc107)" opacity="0.6"/>' +
    '<circle cx="150" cy="36" r="4" fill="var(--bs-primary, #0d6efd)" opacity="0.35"/>' +
    // Open crate: back rim, then left/right faces for a simple 3D look
    '<path d="M58 66 L100 50 L142 66 L100 82 Z" fill="var(--bs-tertiary-bg, #e9ecef)" stroke="var(--bs-border-color, #ced4da)" stroke-width="2" stroke-linejoin="round"/>' +
    '<path d="M58 66 L58 106 L100 122 L100 82 Z" fill="var(--bs-secondary-bg, #e9ecef)" stroke="var(--bs-border-color, #ced4da)" stroke-width="2" stroke-linejoin="round"/>' +
    '<path d="M142 66 L142 106 L100 122 L100 82 Z" fill="var(--bs-body-bg, #f8f9fa)" stroke="var(--bs-border-color, #ced4da)" stroke-width="2" stroke-linejoin="round"/>' +
    '<path d="M70 84 L92 92 M70 94 L92 102" stroke="var(--bs-border-color, #ced4da)" stroke-width="2" stroke-linecap="round" opacity="0.6"/>' +
    // Magnifying glass, tilted over the crate's open top
    '<circle cx="132" cy="46" r="19" fill="var(--bs-body-bg, #fff)" stroke="var(--bs-secondary-color, #6c757d)" stroke-width="5"/>' +
    '<line x1="145" y1="59" x2="160" y2="74" stroke="var(--bs-secondary-color, #6c757d)" stroke-width="6" stroke-linecap="round"/>' +
  '</svg>';

function _gtableEmptyHtml(imageUrl, captionText) {
  var img = imageUrl
    ? '<img src="' + imageUrl + '" alt="" class="gtable-empty-img">'
    : '<span class="gtable-empty-img d-inline-block">' + GTABLE_EMPTY_SVG + '</span>';
  var caption = captionText || 'No matching records found.';
  return '<div class="gtable-empty">' + img +
         '<div class="gtable-empty-text">' + caption + '</div></div>';
}


// ── Date display (2026-11-04, Pankaj) ────────────────────────────────────────
// Every Global Table shows dates the same way: "04 Nov 2026 17:42" when the
// value has a time, "04 Nov 2026" when it is a date only (no invented 00:00).
// Recognised in a cell when a whole text piece is a date: DD-MM-YYYY,
// YYYY-MM-DD, DD/MM/YYYY, "04 Nov 2026" / "04-Nov-2026", each optionally with
// HH:MM[:SS]. Cells of a DOM table are rewritten before DataTables reads them,
// and get data-order="YYYYMMDDHHMMSS" so the column sorts by the real date;
// server-side / ajax rows are rewritten as they are created (sorting there is
// the server's). Opt out: opts.dates === false, class "gt-no-dates" on the
// table, or "gt-keep-date" on a <th> (that column) / <td> (that cell).
// window.gtParseDate / gtFormatDate / gtIsoDate are shared with page scripts
// (filters, exports) so they read the new text back correctly.
// gtParseDate / gtFormatDate / gtIsoDate / _gtSortKey live in
// static/js/date-export.js (loaded first by base.html) so page exports share them.
var gtParseDate = window.gtParseDate, gtFormatDate = window.gtFormatDate, _gtSortKey = window.gtSortKey;

// Rewrite the date text pieces inside the given rows. Returns, per column
// index, whether any cell of it was a date (used to fill data-order).
function gtFormatDateRows(rows, keepCols, setOrder) {
  var dateCols = {};
  for (var r = 0; r < rows.length; r++) {
    var cells = rows[r].children;
    for (var c = 0; c < cells.length; c++) {
      var td = cells[c];
      if (td.tagName !== 'TD' || keepCols[c] || (td.classList && td.classList.contains('gt-keep-date'))) continue;
      var walker = document.createTreeWalker(td, NodeFilter.SHOW_TEXT, null), node, only = null, pieces = 0, other = false;
      while ((node = walker.nextNode())) {
        var raw = node.nodeValue;
        if (!raw || !raw.trim()) continue;
        var par = node.parentNode && node.parentNode.nodeName;
        if (par === 'SCRIPT' || par === 'STYLE' || par === 'TEXTAREA' || par === 'OPTION') { other = true; continue; }
        var p = gtParseDate(raw);
        if (p) {
          var lead = raw.match(/^\s*/)[0], trail = raw.match(/\s*$/)[0];
          node.nodeValue = lead + gtFormatDate(p) + trail;
          pieces++; only = p;
        } else { other = true; }
      }
      if (setOrder && pieces === 1 && !other && !td.hasAttribute('data-order') && !td.hasAttribute('data-sort')) {
        td.setAttribute('data-order', _gtSortKey(only));
        dateCols[c] = true;
      }
    }
  }
  return dateCols;
}

// Table controls (2026-12-03, Pankaj) — every Global Table inside a card:
//   card header:  [Title] [search box] [View dropdown] [yellow count] ...... [header buttons]
//   toolbar row:  [page filters / pills that sat in the search slot] ...... [pagination]
// Without a card header the same three lead the toolbar row instead.
// Bulk-action buttons in the card header (disabled until rows are ticked)
// stay hidden until a row checkbox is ticked — gtBulkWatch.
// A page that adds its own search box after init calls gtPlaceSearch($top, $input).
window.gtPlaceSearch = function ($top, $search) {
  $top = $($top); $search = $($search);
  var first = $top.children().first();
  if (!first.length) return;
  var $len = $top.find('.dataTables_length').first();
  var $info = $top.find('.dataTables_info').first();
  var $filter = $top.find('.dataTables_filter').first();
  if ($search.length) {
    $search.addClass('gtable-search-input').attr('placeholder', 'Scan/Type here');
    // One search box per table: another one already placed gives way.
    var $card0 = $top.closest('.card');
    var gid0 = $top.attr('data-gt-id') || '';
    $top.find('.gtable-search-input').add($card0.children('.card-header').find('.gtable-search-input').filter(function () {
      var tl = this.closest('.gt-hdr-tools[data-for]');          // another table's own box stays
      return !tl || tl.getAttribute('data-for') === gid0;
    })).not($search).hide();
    // The table's built-in search box gives way to the page's own one too —
    // otherwise it would move into the header as a second box (2026-12-04).
    $top.find('.dataTables_filter input[type=search]').not($search).each(function () {
      var box = this.closest('label') || this;
      if (box.closest('.dataTables_filter') && box !== this && !$(box).find($search).length) box.style.display = 'none';
      else this.style.display = 'none';
    });
    var $lbl = $search.parent('label');
    if ($lbl.length && $lbl.closest('.dataTables_filter').length) $search.insertBefore($lbl);
    if ($lbl.length && !$lbl.children().length && !$.trim($lbl.text())) $lbl.remove();
  }
  var $card = $top.closest('.card');
  var $head = $card.children('.card-header').first();
  var gid = $top.attr('data-gt-id') || '';
  var $tools = $top.find('.gt-hdr-tools').first();
  var $mine = $head.find('.gt-hdr-tools').filter(function () { return this.getAttribute('data-for') === gid; });
  var $others = $head.find('.gt-hdr-tools').not($mine);
  var $pane = $top.closest('.tab-pane');
  var inPane = $pane.length && $pane.closest('.card')[0] === $card[0];
  if ($tools.length) {
    // already placed in the toolbar row (a card holding more than one table)
  } else if ($head.length && $others.length && inPane) {
    // Tables in Pending / Approved / … tab panes (2026-12-04, Pankaj): each
    // gets its own search + count beside the title; only the open pane's show.
    $tools = $mine.first();
    if (!$tools.length) {
      $tools = $('<div class="d-flex align-items-center flex-nowrap gap-2 gt-hdr-tools"></div>').attr('data-for', gid);
      var $l0 = $others.first().parent('.gt-hdr-left');
      if ($l0.length) $l0.append($tools); else $others.last().after($tools);
    }
  } else if ($head.length && !$others.length) {
    $tools = $mine.first();
    if (!$tools.length) {
      // [Title + tools] stay together on the left; the header's own right side keeps its place.
      // The title itself (2026-12-04): search + count go right after it, even
      // when the title shares a row with filters / pill tabs.
      var $title = $head.find('h1, h2, h3, h4, h5, h6, .card-title, strong, b, .fw-semibold, .fw-bold').filter(function () {
        return $.trim($(this).text()) && !$(this).closest('button, a, .btn, .nav, .dropdown-menu, label, .badge, .gt-hdr-tools, .ms-multiselect').length;
      }).first();
      if (!$title.length) {
        // Title written straight into the header ("<i></i>Sales Orders"): wrap
        // the leading icon + text so search + count go after the words (2026-12-04).
        var lead = [];
        for (var cn = $head[0].firstChild; cn; cn = cn.nextSibling) {
          if (cn.nodeType === 3 || (cn.nodeType === 1 && /^(I|SMALL|SPAN|B|STRONG|EM)$/.test(cn.tagName) && !$(cn).is('.badge, .btn'))) lead.push(cn);
          else if (cn.nodeType === 1) break;
        }
        if (lead.some(function (n) { return $.trim(n.textContent); })) {
          $title = $('<span class="fw-semibold gt-hdr-title"></span>').insertBefore(lead[0]);
          lead.forEach(function (n) { $title[0].appendChild(n); });
        }
      }
      if (!$title.length) { $title = $head.children().first(); if ($title.is('ul, nav, .nav, .btn, button')) $title = $(); }
      var $left = $('<div class="d-flex align-items-center flex-wrap gap-2 gt-hdr-left"></div>');
      $tools = $('<div class="d-flex align-items-center flex-nowrap gap-2 gt-hdr-tools"></div>').attr('data-for', gid);
      if ($title.length) { $title.before($left); $left.append($title); }
      else $head.prepend($left);
      $left.append($tools);
    }
  } else {
    $tools = $('<div class="d-flex align-items-center flex-nowrap gap-2 gt-hdr-tools"></div>');
    first.prepend($tools);
  }
  var $wrap = $top.closest('.dataTables_wrapper');
  if (!$len.length) $len = $wrap.find('.gt-pager .dataTables_length').first();
  if (!$info.length) $info = $tools.find('.dataTables_info').first();
  // The View dropdown is only as wide as the number picked (not its widest option).
  if ($len.length) {
    var sel = $len.find('select')[0];
    if (sel && !sel.__gtFit) {
      sel.__gtFit = true;
      var fit = function () {
        var cs = getComputedStyle(sel), c = fit.c || (fit.c = document.createElement('canvas').getContext('2d'));
        c.font = cs.fontWeight + ' ' + cs.fontSize + ' ' + cs.fontFamily;
        var txt = sel.options[sel.selectedIndex] ? sel.options[sel.selectedIndex].text : '';
        sel.style.setProperty('width', Math.ceil(c.measureText(txt).width + parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight) + 4) + 'px', 'important');
      };
      $(sel).on('change', fit);
      setTimeout(fit, 0);
    }
  }
  // Always first: search, count — then anything else (page filters, pills).
  // The View dropdown sits in the floating pagination (2026-12-04, Pankaj).
  // A rebuilt table (destroy + init) leaves its old count behind in the header,
  // because the count was moved out of the table's own wrapper: drop it (2026-12-12 fix).
  if ($info.length) { $tools.find('.dataTables_info').not($info).remove(); $tools.prepend($info); }
  if ($search.length) $tools.prepend($search);
  // Page filters / buttons put into .dataTables_filter (now or later) lead the toolbar row.
  if ($filter.length) first.prepend($filter);
  // With a card header, everything else in the toolbar row (page filters,
  // entity / flow pills …) moves up beside the count too, so the table sits
  // right under the header with no row in between (2026-12-03, Pankaj).
  if ($tools.closest('.card-header').length) {
    // Filters (checkboxes, dropdowns, dates) go to the right side of the
    // header; pill tabs stay beside the count (2026-12-04, Pankaj).
    var $right = $head.find('.gt-hdr-right').filter(function () { return (this.getAttribute('data-for') || '') === gid; }).first();
    var isFilter = function (el) {
      var $e = $(el);
      if ($e.is('.nav, .pill-tabs, [role=tablist]') || $e.find('.nav, .pill-tabs, [role=tablist]').length) return false;
      var shown = function () {
        return this.type !== 'hidden' && !$(this).closest('.d-none, [hidden]').length &&
               !$(this).parents().addBack().filter(function () { return this.style && this.style.display === 'none'; }).length;
      };
      if (!$e.filter(shown).length) return false;
      return $e.is('select, input, .form-check, label') || $e.find('select, input:not(.gtable-search-input), .form-check').filter(shown).length > 0;
    };
    $top.children().each(function () {
      $(this).children().not('.gt-hdr-tools, .dataTables_paginate').each(function () {
        if (!isFilter(this)) { $tools.append(this); return; }
        if (!$right.length) {
          $right = $('<div class="gt-hdr-right"></div>').attr('data-for', gid);
          var $grp = $tools.closest('.gt-hdr-left');
          var $top0 = $grp.parentsUntil($head).last();
          ($top0.length ? $top0 : $grp).after($right);
        }
        $right.append(this);
      });
    });
  }
  // Pagination (2026-12-03, Pankaj): bottom centre of the table, floating
  // over the last rows while the table scrolls, never outside the table.
  // [View ▾] [‹ 1 2 ›] in one floating box (2026-12-04).
  var $pag = $top.find('.dataTables_paginate').first();
  var $lenTop = $len.closest('.gt-pager').length ? $() : $len;
  if (($pag.length || $lenTop.length) && $wrap.length) {
    var $pager = $wrap.children('.gt-pager');
    if (!$pager.length) $pager = $('<div class="gt-pager"></div>').appendTo($wrap);
    var $box = $pager.children('.gt-pager-box');
    if (!$box.length) $box = $('<div class="gt-pager-box"></div>').appendTo($pager);
    if ($lenTop.length) $box.prepend($lenTop);
    if ($pag.length) $box.append($pag);
    setTimeout(gtPagerFollow, 0);
    $wrap.find('table').first().off('draw.gtpf').on('draw.dt.gtpf', function () { setTimeout(gtPagerFollow, 0); });
  }
  if ($head.length && $wrap.length) {
    gtTabFloat($card, $wrap);
    // Notes between the card header and the table are not shown (2026-12-04, Pankaj).
    var $cb = $wrap.closest('.card-body');
    for (var nd = $wrap[0]; $cb.length && nd && nd !== $cb[0] && nd !== $card[0]; nd = nd.parentElement) {
      $(nd).prevAll('p.small, p.text-muted, .form-text, div.small.text-muted').each(function () {
        if (!this.id && !$(this).find('input, select, button, .btn, table').length) $(this).addClass('gt-note-off');
      });
    }
  }
  // A toolbar row left with nothing in it takes no room — re-checked whenever
  // a page adds a filter / pill into it later.
  var recheck = function () {
    $top.toggleClass('gt-top-empty', !$top.find('input, select, button, a, label, .badge, span').filter(function () {
      return this.style.display !== 'none' && !this.closest('.d-none, [hidden]') && (this.matches('input, select, button') || $.trim(this.textContent));
    }).length);
  };
  recheck();
  if (!$top[0].__gtObs && window.MutationObserver) {
    $top[0].__gtObs = new MutationObserver(recheck);
    $top[0].__gtObs.observe($top[0], { childList: true, subtree: true, attributes: true, attributeFilter: ['class', 'style', 'hidden'] });
  }
  if ($head.length) gtBulkWatch($head, $card);
  if ($head.length) gtPaneTools($head);
  setTimeout(gtHdrFit, 0);
};

// Only the search + count of the table in the open tab pane show (2026-12-04).
function gtPaneTools($head) {
  $($head).find('.gt-hdr-tools[data-for], .gt-hdr-right[data-for]').each(function () {
    var t = document.getElementById(this.getAttribute('data-for'));
    var pane = t && t.closest('.tab-pane');
    if (pane) this.classList.toggle('d-none', !pane.classList.contains('active'));
  });
}
if (!window.__gtPaneTools) {
  window.__gtPaneTools = true;
  document.addEventListener('shown.bs.tab', function () {
    document.querySelectorAll('.card-header').forEach(function (h) { if (h.querySelector('.gt-hdr-tools[data-for]')) gtPaneTools(h); });
  });
}

// Grade pill tabs (.ms-gtabs, 2026-12-04, Pankaj): instead of a row of pills
// above the table, one floating button at the bottom left of the table shows
// the tab picked ("All 18,048"); hovering it opens the tabs, a click picks one.
// The real <ul> moves into the button's menu, so ms-card.js keeps working; it
// goes back to its own place when the table is destroyed (rebuilt pages).
function gtMakeTabFloat(ul) {
  var home = $('<span class="gt-tabfloat-home d-none"></span>').insertAfter(ul)[0];
  var $fl = $('<div class="gt-tabfloat"><button type="button" class="gt-tabfloat-btn"></button><div class="gt-tabfloat-menu"></div></div>');
  $fl.data('gtHome', home);
  $fl.children('.gt-tabfloat-menu').append(ul);
  var btn = $fl.children('.gt-tabfloat-btn')[0];
  var label = function () {
    var a = ul.querySelector('.nav-link.active') || ul.querySelector('.nav-link');
    btn.innerHTML = (a ? a.innerHTML : 'All') + '<i class="bi bi-chevron-up gt-tabfloat-caret"></i>';
  };
  label();
  new MutationObserver(label).observe(ul, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['class'] });
  // Click to open / close (2026-12-04, Pankaj — was hover); picking a grade
  // or clicking anywhere else closes it.
  $(btn).on('click', function (e) { e.stopPropagation(); $('.gt-tabfloat.gt-tf-open').not($fl).removeClass('gt-tf-open'); $fl.toggleClass('gt-tf-open'); });
  $(ul).on('click', '.nav-link', function () { $fl.removeClass('gt-tf-open'); });
  return $fl;
}
$(document).on('click', function (e) { if (!$(e.target).closest('.gt-tabfloat').length) $('.gt-tabfloat.gt-tf-open').removeClass('gt-tf-open'); });
// Tabs over a card grid (no table, e.g. Model Cards): the button sticks to the
// bottom left of the card while it scrolls (2026-12-04).
$(function () {
  document.querySelectorAll('ul.ms-gtabs[data-tabfloat="sticky"]').forEach(function (ul) {
    var slot = ul.closest('.card') && ul.closest('.card').querySelector('.mcd-tabfloat-slot');
    if (slot && !ul.closest('.gt-tabfloat')) $(slot).append(gtMakeTabFloat(ul));
  });
});
function gtTabFloat($card, $wrap) {
  var $pager = $wrap.children('.gt-pager');
  if (!$pager.length) return;
  var $fl = $card.find('.gt-tabfloat').filter(function () { return !this.closest('.dataTables_wrapper'); }).first();
  var ul = $fl.length ? $fl.find('ul.ms-gtabs')[0] : $card.find('ul.ms-gtabs').filter(function () { return !this.closest('.gt-tabfloat') && this.getAttribute('data-tabfloat') !== 'sticky'; })[0];
  if (!ul) return;
  var home = $fl.length ? $fl.data('gtHome') : null;
  var mark = home || ul;
  // Only for the first table after the tabs
  var nextWrap = $card.find('.dataTables_wrapper').toArray().filter(function (w) {
    return mark.compareDocumentPosition(w) & Node.DOCUMENT_POSITION_FOLLOWING;
  })[0];
  if (nextWrap !== $wrap[0]) return;
  if (!$fl.length) { $fl = gtMakeTabFloat(ul); home = $fl.data('gtHome'); }
  $pager.prepend($fl);
  $wrap.find('table').first().off('destroy.gttf').on('destroy.dt.gttf', function () {
    $(home).append($fl);            // park it until the table is built again
  });
}

// A row's Action cell with only one button shows it solid (primary look),
// never outline (2026-12-04, Pankaj).
function gtSoloButtons(table) {
  $(table).find('tbody > tr').each(function () {
    var td = this.lastElementChild;
    if (!td) return;
    var btns = $(td).find('.btn').filter(function () {
      return !this.closest('.dropdown-menu') && !$(this).closest('.d-none, [hidden]').length && this.style.display !== 'none';
    });
    if (btns.length !== 1) return;
    var b = btns[0], m = /(^|\s)btn-outline-(\w+)/.exec(b.className);
    if (m && m[2] !== 'secondary' && m[2] !== 'light' && m[2] !== 'dark') {
      b.classList.remove('btn-outline-' + m[2], 'bg-white'); b.classList.add('btn-' + m[2], 'gt-solo');
    }
  });
}
if (!window.__gtSolo) {
  window.__gtSolo = true;
  $(document).on('draw.dt', function (e) { gtSoloButtons(e.target); });
}

// Floating pagination (2026-12-03): the pager sits at the bottom centre of
// its table; when the table runs past the bottom of the screen it moves up to
// stay in view, but never above the table's own top rows.
function gtPagerFollow() {
  var vh = window.innerHeight || document.documentElement.clientHeight;
  document.querySelectorAll('.dataTables_wrapper > .gt-pager').forEach(function (pg) {
    var w = pg.parentNode, r = w.getBoundingClientRect();
    // The pager shows only when it's needed (2026-12-04, Pankaj): more than
    // 12 rows (the standard first page) after search / filters. Fewer rows —
    // or none — and there's nothing to page through.
    var empty = false;
    try {
      var tb = w.id ? document.getElementById(w.id.replace(/_wrapper$/, '')) : null;
      empty = !!(tb && $(tb).DataTable().page.info().recordsDisplay <= 12);
    } catch (e) {}
    pg.style.display = empty ? 'none' : '';
    if (!r.height || empty) return;
    // The visible bottom: the screen, or a scrolling panel the table sits in.
    var limit = vh;
    for (var el = w.parentElement; el && el !== document.body; el = el.parentElement) {
      var oy = getComputedStyle(el).overflowY;
      if ((oy === 'auto' || oy === 'scroll') && el.scrollHeight > el.clientHeight) { limit = Math.min(limit, el.getBoundingClientRect().bottom); break; }
    }
    // Screen px -> the table's own CSS px (tables can sit in a zoomed card).
    var scale = w.offsetHeight ? r.height / w.offsetHeight : 1;
    var room = Math.max(0, r.height - pg.offsetHeight * scale - 70 * scale);   // keep clear of the header rows
    // Whole pixels only: a fractional shift renders the pager blurry (2026-12-04).
    var lift = Math.round(Math.min(room, Math.max(0, r.bottom - limit + 6 * scale)) / (scale || 1));
    pg.style.transform = lift ? 'translateY(' + (-lift) + 'px)' : '';
  });
}
// A card header that cannot fit title + search + pills + filters on one line
// even with the search box at its 100px minimum wraps instead of overlapping (2026-12-04).
function gtHdrFit() {
  document.querySelectorAll('.card > .card-header').forEach(function (h) {
    if (!h.querySelector('.gt-hdr-left') || !h.offsetParent) return;
    // The search box is open over the filters (header-search.js): it overflows on
    // purpose, so measuring now would wrap a header that fits (2026-12-23).
    if (h.querySelector('.gt-sw-open')) return;
    // Try one line (layout only — nothing is painted in between); wrap when
    // anything other than the search box is squeezed below its content.
    var was = h.classList.contains('gt-hdr-wrap');
    if (was) h.classList.remove('gt-hdr-wrap');
    var squeezed = [].some.call(h.querySelectorAll(':scope > *, :scope > * > *, .gt-hdr-left > *, .gt-hdr-tools > *'), function (el) {
      return el.offsetParent && el.tagName !== 'INPUT' && el.scrollWidth > el.offsetWidth + 1;
    }) || h.scrollWidth > h.clientWidth + 1;
    if (squeezed) h.classList.add('gt-hdr-wrap');
  });
}
if (!window.__gtPagerFollow) {
  window.__gtPagerFollow = true;
  var gtPfRaf = 0, gtPfQueue = function () { if (!gtPfRaf) gtPfRaf = requestAnimationFrame(function () { gtPfRaf = 0; gtPagerFollow(); }); };
  window.addEventListener('scroll', gtPfQueue, { passive: true, capture: true });
  window.addEventListener('resize', gtPfQueue);
  document.addEventListener('shown.bs.tab', gtPfQueue);
  setInterval(gtPfQueue, 1000);   // tables that grow / collapse without a scroll
  window.addEventListener('resize', function () { requestAnimationFrame(gtHdrFit); });
  document.addEventListener('shown.bs.tab', function () { requestAnimationFrame(gtHdrFit); });
  setInterval(gtHdrFit, 1500);
}

// gtWhere(dt, selector) — find a table control wherever it now lives: in the
// table's own wrapper, or beside its card header title (.gt-hdr-tools). Use it
// instead of $(dt.table().container()).find(…) for the search box, the
// .dataTables_filter slot, the View dropdown or the count (2026-12-03).
window.gtWhere = function (dt, sel) {
  var api = dt && dt.table ? dt : (window.jQuery && $.fn.dataTable.isDataTable(dt) ? $(dt).DataTable() : null);
  if (!api) return $();
  var wrap = api.table().container(), id = api.table().node().id || '';
  var $tools = $(wrap).closest('.card').find('.gt-hdr-tools, .gt-hdr-right').filter(function () {
    return (this.getAttribute('data-for') || '') === id;
  });
  return $(wrap).find(sel).add($tools.find(sel)).add($tools.filter(sel));
};

// Bulk actions (2026-12-03): a card-header button that is disabled while no
// row is ticked (Assign, Flag Items (0), Delete Selected (0) …) is hidden
// until a row checkbox in the card's table is ticked.
function gtBulkWatch($head, $card) {
  var head = $head[0];
  if (!head || head.getAttribute('data-gt-bulk')) return;
  head.setAttribute('data-gt-bulk', '1');
  var anyTicked = function () {
    return $card.find('table tbody input[type=checkbox]:checked').length > 0;
  };
  var sync = function () {
    var on = anyTicked();
    head.querySelectorAll('button, a.btn').forEach(function (b) {
      if (b.closest('.gt-hdr-tools') || b.closest('.dropdown-menu')) return;
      if (!b.classList.contains('gt-bulk') && b.hasAttribute('disabled')) b.classList.add('gt-bulk');
      if (b.classList.contains('gt-bulk')) b.classList.toggle('gt-bulk-off', !on && b.hasAttribute('disabled'));
    });
  };
  new MutationObserver(function () { sync(); }).observe(head, { subtree: true, childList: true, attributes: true, attributeFilter: ['disabled'] });
  $card.on('change.gtbulk draw.dt', function () { setTimeout(sync, 0); });
  sync();
}


function initGlobalTable(tableSelector, dtOptions, opts) {
  opts = opts || {};
  dtOptions = dtOptions || {};
  var $table = $(tableSelector);
  $table.addClass('gtable');
  // Tag the table's card so its header gets the shared Global Table header
  // colour (.gtable-card > .card-header in app.css).
  $table.closest('.card').addClass('gtable-card');
  // Global Table inside a tab (.tab-pane): the tab already names the table,
  // so its card header is hidden (unless it carries buttons/inputs the table
  // needs), and the table wrapper gets the same padding as a card body
  // (.gtable-in-tab in app.css).
  var $pane = $table.closest('.tab-pane');
  if ($pane.length) {
    var $tabCard = $table.closest('.card');
    if ($tabCard.length && $pane.has($tabCard).length) {
      $tabCard.addClass('gtable-in-tab');
      var $hdr = $tabCard.children('.card-header');
      // data-show-header on the card-header keeps it (2026-11-08, Production
      // Manager tabs).
      if ($hdr.length && !$hdr.is('[data-show-header]') && !$hdr.find('button, a.btn, input, select').length) {
        $hdr.addClass('gtable-tab-hidden-header');
      }
    }
  }

  // Caller may still pass language.emptyTable (plain text, e.g. "No L3/L4
  // work orders assigned.") — captured before the deep-merge below so it
  // becomes the caption under the shared image instead of replacing it.
  // opts.emptyImage overrides the default SVG with a page-specific image
  // (e.g. a branded "no results" illustration); still capped at 200px via
  // .gtable-empty-img in app.css regardless of the image's native size.
  //
  // Two distinct DataTables language keys need this treatment, not just one:
  // emptyTable fires when the table's underlying data source has zero rows
  // (what the As-Is Lot table bug was about); zeroRecords fires separately
  // when a search/filter narrows an otherwise non-empty table down to zero
  // matches — DataTables never falls back from one to the other, so leaving
  // zeroRecords unset meant every "search filtered to zero rows" case fell
  // straight through to DataTables' own plain-text default and never showed
  // the illustration at all. Both are wired to the same image; only the
  // caption text differs, and zeroRecords keeps DataTables' own familiar
  // wording as the default so a filtered-to-zero result doesn't read as if
  // the table has no data at all.
  var emptyTableCaption = (dtOptions.language && dtOptions.language.emptyTable) || null;
  var zeroRecordsCaption = (dtOptions.language && dtOptions.language.zeroRecords) || 'No matching records found.';
  var emptyTableHtml = _gtableEmptyHtml(opts.emptyImage, emptyTableCaption);
  var zeroRecordsHtml = _gtableEmptyHtml(opts.emptyImage, zeroRecordsCaption);

  var clampLength = opts.clampLength || 32;
  var columnDefs = (dtOptions.columnDefs || []).slice();
  // Action column never sorts (2026-10-18): when the last header reads
  // "Action"/"Actions" (or is blank, i.e. a buttons-only column), it is made
  // non-orderable. Pushed after the caller's own columnDefs, so a page that
  // explicitly sets orderable on that column still wins.
  var lastHead = $(tableSelector).find('thead tr').first().children('th').last();
  if (lastHead.length && /^(actions?)?$/i.test($.trim(lastHead.text()))) {
    columnDefs.push({ targets: -1, orderable: false });
  }
  // Checkbox column never sorts (2026-11-08, Pankaj): when the first header
  // holds a checkbox (Select All) or the first body cell does, column 0 is
  // made non-orderable — same rule as the Action column above, and a page's
  // own columnDefs still win. With no order given, the table keeps the
  // order the rows arrive in (the server's / page's own order) instead of
  // "sorting" by the checkbox column — same rows, same order as before.
  var $firstHead = $(tableSelector).find('thead tr').first().children('th').first();
  var cbFirst = $firstHead.find('input[type="checkbox"]').length > 0 ||
                $(tableSelector).find('tbody tr:first-child td:first-child input[type="checkbox"]').length > 0;
  if (cbFirst) {
    columnDefs.push({ targets: 0, orderable: false });
    if (dtOptions.order === undefined) dtOptions = $.extend({}, dtOptions, { order: [] });
  }
  // opts.clamp === false skips the clamp renderer entirely (2026-10-19): on a
  // DOM-sourced table any columns.render makes DataTables rewrite every
  // cell's innerHTML at init, which on a 10,000-row table (Parts Manager →
  // Part Requests) took tens of seconds. Big tables opt out.
  if (opts.clamp !== false) columnDefs.push({
    // No clampColumns given → every column. HTML-bearing cells (badges,
    // links, buttons — the norm for id/status/action columns) are always
    // left untouched regardless of length; only cells DataTables would
    // otherwise render as bare text are candidates for clamping.
    targets: (opts.clampColumns && opts.clampColumns.length) ? opts.clampColumns : '_all',
    render: function (data, type) {
      if (type !== 'display' || data === null || data === undefined) return data;
      var text = String(data);
      // < not <= : a value of exactly clampLength characters (e.g. a CPU
      // string landing right at 32) still clamps — "at or over" the
      // threshold, not strictly "over" it. Found 2026-09-02: real CPU values
      // cluster right around this boundary ("Intel Core i7-10810U @ 1.61 GHz"
      // is exactly 32 chars) and were silently slipping through untouched.
      if (text.length < clampLength || text.indexOf('<') !== -1) return data;
      var escaped = $('<div>').text(text).html().replace(/"/g, '&quot;');
      return '<span class="gtable-clamp2" title="' + escaped + '">' + text + '</span>';
    },
  });

  var freeze = opts.freeze !== false;
  var base = {
    pageLength: 12,
    pagingType: 'gtable_numbers',
    dom: '<"gtable-top d-flex justify-content-between align-items-center flex-wrap gap-2 mb-2"' +
           '<"d-flex align-items-center flex-wrap gap-2"li>' +
           '<"d-flex align-items-center flex-wrap gap-2"fp>' +
         '>rt',
    language: {
      search: '',
      lengthMenu: '_MENU_',      // no label (was "Page view:", 2026-12-03, Pankaj)
      searchPlaceholder: 'Scan/Type here',
      info: '<span class="badge text-bg-warning gtable-count-badge">_TOTAL_</span>',
      infoEmpty: '<span class="badge text-bg-warning gtable-count-badge">0</span>',
      infoFiltered: '',
      // Chevron icons instead of "Previous"/"Next" text — the page-number
      // links (1, 2, ..., last) are untouched, this only swaps the two
      // end buttons.
      paginate: {
        previous: '<i class="bi bi-chevron-left"></i>',
        next: '<i class="bi bi-chevron-right"></i>',
      },
    },
  };
  if (freeze) base.scrollX = true;

  var merged = $.extend(true, {}, base, dtOptions);
  merged.columnDefs = columnDefs; // set post-merge — array-of-objects deep-extend would merge by index, not append
  merged.language.emptyTable = emptyTableHtml; // set post-merge — always the image+caption wrapper, never a caller's bare string
  merged.language.zeroRecords = zeroRecordsHtml; // same wrapper for the "search filtered to zero" case — see note above

  // Date display (2026-11-04) — see gtFormatDateRows above.
  var gtDates = opts.dates !== false && !$table.hasClass('gt-no-dates');
  var gtKeepCols = {};
  if (gtDates) {
    $table.find('thead tr').first().children('th').each(function (i) { if ($(this).hasClass('gt-keep-date')) gtKeepCols[i] = true; });
    var domRows = $table.children('tbody').children('tr').get();
    if (domRows.length && !merged.serverSide && !merged.ajax) {
      var dc = gtFormatDateRows(domRows, gtKeepCols, true);
      // DataTables reads data-order per column — every cell of a date column
      // needs one, or the column falls back to sorting by text.
      Object.keys(dc).forEach(function (c) {
        domRows.forEach(function (tr) {
          var td = tr.children[c];
          if (td && td.tagName === 'TD' && !td.hasAttribute('data-order') && !td.hasAttribute('data-sort') && !td.hasAttribute('colspan')) {
            td.setAttribute('data-order', '');
          }
        });
      });
    }
    var callerCreated = merged.createdRow;
    merged.createdRow = function (row) {
      gtFormatDateRows([row], gtKeepCols, false);
      if (callerCreated) return callerCreated.apply(this, arguments);
    };
  }

  // Short server-side requests (2026-12-09): DataTables sends columns[i][data|name|
  // searchable|orderable|search][...] for every column — on a 26-column table
  // (Dealer Management) that made a ~6 KB URL, which production's HTTP/2 proxy
  // refused (ERR_HTTP2_PROTOCOL_ERROR / CONNECTION_CLOSED), so the rows never
  // drew. No endpoint reads columns[...] (sorting uses order[0][column]), so it
  // is dropped; a table that needs it passes gtKeepColumns: true.
  if (merged.serverSide && merged.ajax && typeof merged.ajax !== 'function' && !merged.gtKeepColumns) {
    if (typeof merged.ajax === 'string') merged.ajax = { url: merged.ajax };
    var gtCallerData = merged.ajax.data;
    merged.ajax.data = function (d, settings) {
      delete d.columns;
      if (typeof gtCallerData === 'function') { var r = gtCallerData(d, settings); if (r !== undefined) return r; }
      else if (gtCallerData && typeof gtCallerData === 'object') $.extend(d, gtCallerData);
      return d;
    };
  }
  delete merged.gtKeepColumns;
  var dt = $table.DataTable(merged);
  $table.removeClass('gt-pre');

  // Loading rows (2026-12-13, Pankaj): a table whose rows arrive after the page
  // opens (ajax / serverSide, or data: [] that the page fills by fetch) shows
  // grey shimmer rows while it waits, instead of an empty card or "No data".
  // (data: [] tables opt in with opts.loadingRows: true.)
  // Only when it has no rows yet; a reload of a table that already has rows
  // keeps them. A data: [] table stops at its first rows, at a page draw after
  // the first 400 ms (a fetch that found nothing), or after 8 s.
  // opts.loadingRows === false turns it off.
  (function gtLoadingRows() {
    // data: [] counts only when the page says it fills it later (opts.loadingRows:
    // true) — a page that writes its rows in may simply have none.
    var waits = opts.loadingRows !== false && (merged.serverSide || merged.ajax ||
      (opts.loadingRows === true && Array.isArray(dtOptions.data) && dtOptions.data.length === 0));
    if (!waits) return;
    var loading = true, t0 = Date.now(), busy = false;
    function paint() {
      if (!loading || dt.data().count()) return;
      var n = Math.max(1, dt.settings()[0].aoColumns.filter(function (c) { return c.bVisible; }).length), cells = '';
      for (var c = 0; c < n; c++) cells += '<td><span class="gt-sk" style="width:' + (c === 0 ? 70 : 40 + ((c * 37) % 45)) + '%"></span></td>';
      var rows = '';
      for (var r = 0; r < 6; r++) rows += '<tr class="gt-skel" aria-hidden="true">' + cells + '</tr>';
      $table.children('tbody').html(rows);
      $table.attr('aria-busy', 'true');
    }
    function stop() { if (!loading) return; loading = false; $table.removeAttr('aria-busy'); var $w = $table.closest('.dataTables_wrapper').addClass('gt-rows-in'); setTimeout(function () { $w.removeClass('gt-rows-in'); }, 700); }
    dt.on('processing.dt.gtsk', function (e, s, on) { busy = on; if (on && !dt.data().count()) { loading = true; setTimeout(paint, 0); } });
    dt.on('xhr.dt.gtsk', function () { setTimeout(stop, 0); });
    dt.on('draw.dt.gtsk', function () {
      if (dt.data().count() || (!merged.ajax && !merged.serverSide && Date.now() - t0 > 400)) stop();
      else if (loading || busy) setTimeout(paint, 0);
    });
    setTimeout(function () { if (loading) { stop(); dt.draw(false); } }, 8000);
    paint();
  })();

  // Stage change (2026-12-13, Pankaj): rows that window.gtStageChanged() reloaded.
  // When the fresh rows arrive, a row that is no longer in them slides out
  // (it left this page's filter) before the table draws them.
  dt.on('xhr.dt.gtfx', function (e, s, json) {
    var fx = s._gtFx; if (!fx) return;
    var txt = ''; try { txt = JSON.stringify((json && (json.data || json.aaData)) || json || ''); } catch (x) {}
    fx.leave = fx.barcodes.filter(function (b) { return txt.indexOf(b) === -1; });
  });
  dt.on('preDraw.dt.gtfx', function (e, settings) {
    var fx = settings._gtFx; if (!fx || !fx.leave) return;
    settings._gtFx = null;
    var trs = gtRowsWith($table, fx.leave);
    if (!trs.length || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    trs.forEach(function (tr) { tr.classList.add('gt-leave'); });
    setTimeout(function () { $.fn.dataTable.ext.internal._fnDraw(settings, true); }, 560);
    return false;
  });   // rows beyond the first page were hidden until now (2026-12-10 speed-up)

  // Toolbar layout (2026-12-03, Pankaj), every Global Table:
  //  * the search / scan box takes the left slot and the Page view dropdown
  //    moves to where the search box was (swapped);
  //  * the yellow row-count badge sits right after the search box.
  // Done on the rendered toolbar so per-page dom strings keep working. A page
  // whose own scan box replaces DataTables' (no 'f' in its dom) marks that box
  // .gtable-search to be swapped the same way.
  (function gtToolbarLayout() {
    var $wrap = $table.closest('.dataTables_wrapper');
    var $top = $wrap.find('.gtable-top').first();
    if (!$top.length) return;
    var tid = $table.attr('id');
    $top.attr('data-gt-id', tid || '');
    // The search box: a page's own box for this table (card-header
    // .ms-hdr-search / .gtable-search with data-table) or DataTables' own.
    var $filter = $top.find('.dataTables_filter').first();
    var $own = tid ? $('.ms-hdr-search[data-table="' + tid + '"], .gtable-search[data-table="' + tid + '"]').first() : $();
    var $search = $own.length ? $own
      : $filter.find('input').not('[type=checkbox],[type=radio]').first();
    window.gtPlaceSearch($top, $search);
  })();
  // Rows a page adds or rebuilds after init (rows.add, redraws of rewritten
  // HTML) still show the shared format — display only; sorting/search keep
  // what DataTables cached.
  if (gtDates) dt.on('draw.dt', function () { gtFormatDateRows(dt.rows({ page: 'current' }).nodes().toArray(), gtKeepCols, false); });

  // Column 1 centers (app.css .gtable-checkbox-first) only when it's
  // actually a checkbox — every other table's first column is real content
  // (a name, a tag number, ...) and stays left-aligned like any other
  // column. Detected from the rendered cell, not assumed, so this works
  // regardless of whether the caller mentions checkboxes at all. Runs
  // independently of opts.freeze so the alignment rule doesn't depend on
  // scrollX being enabled.
  var markCheckboxFirstColumn = function () {
    var $firstBodyCell = $table.find('tbody tr:first-child td:first-child');
    var isCheckbox = $firstBodyCell.find('input[type="checkbox"]').length > 0;
    $table.toggleClass('gtable-checkbox-first', isCheckbox);
    // With scrollX the visible header lives in a separate table
    // (.dataTables_scrollHead); give it the same class so the select-all
    // checkbox centres over the row checkboxes (app.css rule above).
    $(dt.table().header()).closest('table').toggleClass('gtable-checkbox-first', isCheckbox);
    return isCheckbox;
  };
  dt.on('draw.dt', markCheckboxFirstColumn);
  markCheckboxFirstColumn();

  // App-wide table look (2026-10-17): navy rounded header, plain white rows,
  // ticked-row highlight, soft shadow — see ".gtable-cards" in app.css.
  // Added on DataTables' own wrapper so every Global Table gets it; a page
  // can opt out with opts.plainStyle = true.
  if (!(opts && opts.plainStyle)) {
    $table.closest('.dataTables_wrapper').addClass('gtable-cards');
  }

  if (freeze) {
    var $scrollWrap = $table.closest('.dataTables_scroll').addClass('gtable-scroll-wrap');
    // Freeze 2 columns when the first is a checkbox (a lone frozen checkbox
    // can't identify the row on its own), otherwise just the 1st. Reuses
    // the same checkbox check above rather than re-detecting it.
    var applyFreezeWidth = function () {
      var twoCols = $table.hasClass('gtable-checkbox-first');
      $scrollWrap.attr('data-freeze-cols', twoCols ? 2 : 1);
      if (twoCols) {
        var $firstBodyCell = $table.find('tbody tr:first-child td:first-child');
        var width = $firstBodyCell.outerWidth() || 0;
        $scrollWrap.get(0).style.setProperty('--gtable-col2-left', width + 'px');
      }
    };
    dt.on('draw.dt', applyFreezeWidth);
    applyFreezeWidth();
    // Frozen header cells on iPhone (2026-12-13): iOS Safari painted the
    // frozen header cells' labels blank (only the sort arrow showed) because
    // they were position:sticky inside the header strip, which is an
    // overflow:hidden box scrolled by script. The header's frozen cells now
    // use position:relative and are shifted by the scroll amount instead
    // (--gt-hx, app.css); the body rows keep sticky, which works there.
    // Row press effect on iPhone (2026-12-13): Safari only applies :active on
    // touch when a touchstart listener exists; one empty passive listener.
    if (!window.__oxyTouchActive) { window.__oxyTouchActive = 1; document.addEventListener('touchstart', function () {}, { passive: true }); }
    var scrollBody = $scrollWrap.find('.dataTables_scrollBody').get(0);
    if (scrollBody) {
      var syncHeadFreeze = function () { $scrollWrap.get(0).style.setProperty('--gt-hx', scrollBody.scrollLeft + 'px'); };
      scrollBody.addEventListener('scroll', syncHeadFreeze, { passive: true });
      dt.on('draw.dt', syncHeadFreeze);
      syncHeadFreeze();
    }
    // Re-measure whenever the table's size changes (2026-12-02): a table drawn
    // while hidden (dashboard pages start on the dashboard view, the data view
    // is display:none) measured a too-small first column, so after View Data
    // the frozen 2nd column slid over the checkboxes on horizontal scroll.
    if (window.ResizeObserver) {
      new ResizeObserver(function () { applyFreezeWidth(); }).observe($table.get(0));
    }
  }

  if (opts.scan && opts.scan.inputId) {
    var checkboxSelector = opts.scan.checkboxSelector || '.rowChk';
    gtWhere(dt, 'input[type="search"]').first()
      .attr({ id: opts.scan.inputId, placeholder: 'Scan/Type here', autocomplete: 'off' })
      .addClass('font-monospace')
      .off();
    initScanSelect({
      inputId: opts.scan.inputId, dt: dt,
      tableSelector: tableSelector, checkboxSelector: checkboxSelector,
      selection: opts.scan.selection, onChange: opts.scan.onChange,
    });
    initTagScanAutocheck({
      inputId: opts.scan.inputId, tableSelector: tableSelector,
      rowCheckboxSelector: checkboxSelector,
    });
  }

  if (opts.selectAll && opts.selectAll.headerSelector) {
    var saHeader = opts.selectAll.headerSelector;
    var saRow = opts.selectAll.rowSelector || '.rowChk';
    var saOnChange = opts.selectAll.onChange || function () {};
    // Delegated from dt.table().container(), not tableSelector — see point
    // 12 in the file doc comment above. Default scope is rows({page:'current'})
    // rather than a bare selector so a deferRender/scrollCollapse table
    // can't accidentally reach into off-page rows that aren't really on
    // screen; for a plain table this matches a bare selector exactly, since
    // DataTables detaches off-page rows from the DOM entirely.
    // opts.selectAll.scope:'search' widens this to every row matching the
    // CURRENT search/filter across every page (rows({search:'applied'})) —
    // for a table whose "select all" should mean "select everything the
    // search box just found", not just the 12 rows currently on screen.
    var saScope = opts.selectAll.scope === 'search' ? { search: 'applied' } : { page: 'current' };
    $(dt.table().container()).on('change', saHeader, function () {
      var checked = $(this).prop('checked');
      $(dt.rows(saScope).nodes()).find(saRow).not(':disabled').prop('checked', checked);   // disabled rows can't be picked (2026-12-13)
      saOnChange();
    });
    // Row checkboxes live in tbody, never relocated by scrollX, so a plain
    // document-level delegation (survives redraws inserting fresh rows) is
    // safe here — no container-scoping needed the way the header above does.
    $(document).on('change', saRow, function () {
      if (!$(this).prop('checked')) $(saHeader).prop('checked', false);
      saOnChange();
    });
    if (opts.selectAll.resetOnDraw) {
      dt.on('draw.dt', function () {
        $(saHeader).prop('checked', false);
        saOnChange();
      });
    }
  }

  // Card-body spacing: a table sitting in a .card-body already gets 1rem of
  // padding (app.css .card-body:has(table)). A table in a tab, or in a card,
  // WITHOUT a .card-body gets the same 1rem on its wrapper instead, so every
  // Global Table has the same breathing room. A table in a tab that is
  // inside a .card-body gets no extra padding (2026-11-08, Pankaj: in-tab
  // tables used to get 2rem — card body + wrapper — instead of 1rem).
  var $wrap = $(dt.table().container());
  if (!$wrap.closest('.card-body').length && ($pane.length || $wrap.closest('.card').length)) {
    $wrap.addClass('gtable-tab-wrap');
    // Widths were measured before the padding existed — re-measure.
    dt.columns.adjust();
  }
  // Header and body columns must line up (2026-10-18): the header's inline
  // sort arrows and 12px padding make header widths depend on CSS that may
  // not be measured yet at init, and server-side rows arrive after init.
  // Re-measure once now and once after the first draw with data.
  dt.columns.adjust();
  // A page that rebuilds its table (destroy + init) can destroy this one before
  // the timer runs; adjusting a destroyed table throws (2026-12-12 fix).
  dt.one('draw.gtableAlign', function () { setTimeout(function () {
    var st = dt.settings()[0];
    if (!st || st.bDestroying || !st.nTable || !document.body.contains(st.nTable) ||
        !$.fn.dataTable.isDataTable(st.nTable) || $(st.nTable).DataTable().settings()[0] !== st) return;
    dt.columns.adjust();
  }, 0); });
  return dt;
}

/* gtJsonRows(tableId, opts) — big tables sent as data (2026-12-10 speed-up).
 * The server (utils/table_rows.rows_as_data) moves a table's rows into
 * <script type="application/json" id="<tableId>Rows">. Call this BEFORE
 * initGlobalTable(sel, opts): it fills opts.data / deferRender / columns /
 * createdRow so only the rows on screen are built. Returns helpers that read a
 * row's attributes and cells whether or not that row has been drawn yet:
 *   attr(idx, name), cellAttr(idx, col, name), node(idx) -> <tr> (built on demand).
 * With no JSON block (old page) it does nothing and the helpers read the DOM. */
window.gtJsonRows = function (tableId, opts) {
  var el = document.getElementById(tableId + 'Rows');
  var ROWS = el ? JSON.parse(el.textContent) : null;
  var api = function () { return $('#' + tableId).DataTable(); };
  var drawn = function (idx) { var d = api().settings()[0].aoData[idx]; return d && d.nTr; };
  if (ROWS) {
    var ncol = $('#' + tableId + ' thead th').length;
    opts.data = ROWS.map(function (r) {
      return r.c.map(function (c) { return c[0]['data-order'] != null ? { display: c[1], '@data-order': c[0]['data-order'] } : c[1]; });
    });
    opts.deferRender = true;
    opts.columns = Array.from({ length: ncol }, function (_, i) {
      return { data: function (row, type, set) {
        if (type === 'set') { row[i] = set; return; }
        var c = row[i];
        if (c && typeof c === 'object') return (type === 'sort' || type === 'type') ? c['@data-order'] : c.display;
        return c == null ? '' : c;
      } };
    });
    var userCreated = opts.createdRow;
    opts.createdRow = function (tr, data, idx, cells) {
      var r = ROWS[idx];
      if (r) {
        Object.keys(r.a).forEach(function (k) { tr.setAttribute(k, r.a[k]); });
        (cells || tr.cells).forEach(function (td, j) {
          var at = (r.c[j] || [])[0] || {};
          Object.keys(at).forEach(function (k) { td.setAttribute(k, at[k]); });
        });
      }
      if (userCreated) userCreated.apply(this, arguments);
    };
  }
  return {
    rows: ROWS,
    attr: function (idx, name) {
      var tr = drawn(idx); if (tr) return tr.getAttribute(name);
      var r = ROWS && ROWS[idx]; return r && r.a[name] != null ? r.a[name] : null;
    },
    cellAttr: function (idx, col, name) {
      var tr = drawn(idx); if (tr) { var td = tr.cells[col]; return td ? td.getAttribute(name) : null; }
      var c = ROWS && ROWS[idx] && ROWS[idx].c[col]; return c && c[0][name] != null ? c[0][name] : null;
    },
    node: function (idx) {
      var tr0 = drawn(idx); if (tr0) return tr0;
      var tr = document.createElement('tr'), r = ROWS && ROWS[idx];
      if (r) {
        Object.keys(r.a).forEach(function (k) { tr.setAttribute(k, r.a[k]); });
        r.c.forEach(function (c) {
          var td = document.createElement('td');
          Object.keys(c[0]).forEach(function (k) { td.setAttribute(k, c[0][k]); });
          td.innerHTML = c[1]; tr.appendChild(td);
        });
      }
      return tr;
    },
  };
};

// ── Stage change in tables (2026-12-13, Pankaj) ───────────────────────────
// window.gtStageChanged([{barcode, to}]) — call after the page itself changed
// those tags' stage (e.g. the Change Stage window). In every table on screen:
// A) the row's Stage badge flips over to the new stage, then
// E) tables that load their rows from the server reload quietly, and a row
//    that no longer fits the page's filter slides out (see the xhr / preDraw
//    hooks in initGlobalTable).
// Returns false when no such table holds those tags — the caller reloads the
// page instead (rows written into the page by the server can't refresh here).
function gtRowTokens(tr) {   // every word in the row's text pieces, plus checkbox / input values
  var set = {}, w = document.createTreeWalker(tr, NodeFilter.SHOW_TEXT), n;
  while ((n = w.nextNode())) n.nodeValue.split(/[\s,;|·]+/).forEach(function (t) { if (t) set[t] = 1; });
  tr.querySelectorAll('input[value]').forEach(function (i) { if (i.value) set[i.value] = 1; });
  return set;
}
function gtRowsWith($table, barcodes) {
  var out = [];
  $table.children('tbody').children('tr').each(function () {
    var tk = gtRowTokens(this);
    for (var i = 0; i < barcodes.length; i++) { if (tk[barcodes[i]]) { this._gtBc = barcodes[i]; out.push(this); break; } }
  });
  return out;
}
window.gtStageChanged = function (changes) {
  if (!window.jQuery || !$.fn.dataTable || !changes || !changes.length) return false;
  var barcodes = changes.map(function (c) { return String(c.barcode); });
  var to = {}; changes.forEach(function (c) { to[c.barcode] = c.to; });
  var reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var handled = false;
  $.fn.dataTable.tables({ visible: true, api: true }).iterator('table', function (settings) {
    var dt = new $.fn.dataTable.Api(settings), $t = $(settings.nTable);
    var trs = gtRowsWith($t, barcodes);
    if (!trs.length) return;
    var ajax = !!(settings.ajax || settings.sAjaxSource);
    if (ajax) handled = true;
    // the Stage column: a header called Stage or Status
    var col = -1;
    $(dt.table().header()).find('th').each(function (i) { if (col < 0 && /^\s*(current\s+)?(stage|status)\s*$/i.test(this.textContent)) col = i; });
    trs.forEach(function (tr) {
      var b = tr._gtBc;
      var cell = col >= 0 ? tr.children[col] : null;
      var badge = cell && (cell.querySelector('.badge') || cell);
      if (!badge) return;
      if (reduce) { if (to[b]) badge.textContent = to[b]; return; }
      badge.classList.remove('gt-flip'); void badge.offsetWidth; badge.classList.add('gt-flip');
      setTimeout(function () { if (to[b]) badge.textContent = to[b]; }, 230);
    });
    if (ajax) setTimeout(function () { settings._gtFx = { barcodes: barcodes }; dt.ajax.reload(null, false); }, 650);
  });
  return handled;
};

