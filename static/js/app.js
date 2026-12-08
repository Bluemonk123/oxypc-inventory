// OxyPC Inventory — General JS

// Tile counts (2026-11-08): Indian short form from one lakh up, same rule as
// templates_config.tile_num -- oxtShort(125000) -> "1.250 Lk",
// oxtShort(24000000, true) -> "₹2.400 Cr". Below a lakh: plain grouping
// (en-US for counts, en-IN for rupees). Use for numbers page JS writes into
// .oxt-* tiles; set el.title = full figure if wanted.
window.oxtShort = function (n, rupee, dec) {
  n = Number(n) || 0;
  var a = Math.abs(n), sign = n < 0 ? '-' : '', cur = rupee ? '\u20B9' : '';
  if (a < 1e5) return sign + cur + Math.round(a).toLocaleString(rupee ? 'en-IN' : 'en-US');
  // Ar (arab = 100 Cr) added 2026-12-06 with the on-screen short amounts.
  var div = a >= 1e9 ? 1e9 : a >= 1e7 ? 1e7 : 1e5, unit = a >= 1e9 ? ' Ar' : a >= 1e7 ? ' Cr' : ' Lk';
  var v = (a / div).toFixed(dec == null ? (rupee ? 2 : 3) : dec);   // rupees 2 decimals (2026-12-04); counts 3 (2026-11-08)
  return sign + cur + v + unit;
};

// Auto-dismiss alerts after 4 seconds — excludes .no-autohide, used by
// persistent status banners (e.g. Attendance's Check-In/Check-Out card)
// that happen to reuse alert-success/alert-info styling but aren't a
// transient toast message.
document.addEventListener('DOMContentLoaded', function () {
  setTimeout(function () {
    document.querySelectorAll('.alert.alert-success:not(.no-autohide), .alert.alert-info:not(.no-autohide)').forEach(function (el) {
      // close() REMOVES the node. An alert inside a modal is a scope/preview
      // panel the modal's JS writes into every time it opens, never a flash
      // message — removing it makes the modal work exactly once per page load.
      if (el.closest('.modal')) return;
      var bsAlert = bootstrap.Alert.getOrCreateInstance(el);
      if (bsAlert) bsAlert.close();
    });
  }, 4000);

  // Sidebar toggle
  var toggleBtn = document.getElementById('sidebarToggle');
  var sidebar = document.getElementById('sidebar');
  var overlay = document.getElementById('sidebar-overlay');

  function closeMobileSidebar() {
    sidebar.classList.remove('show');
    if (overlay) overlay.classList.remove('show');
  }

  if (toggleBtn && sidebar) {
    toggleBtn.addEventListener('click', function () {
      // Same test as the CSS (@media max-width: 768px), not window.innerWidth:
      // on a phone, a page wider than the screen (e.g. a long filter bar)
      // makes innerWidth report that wider width, so the tap toggled the
      // desktop "collapsed" class and the menu never opened (2026-12-04).
      if (window.matchMedia('(max-width: 1179.98px), (pointer: coarse) and (max-height: 500px)').matches) {
        sidebar.classList.toggle('show');
        if (overlay) overlay.classList.toggle('show');
      } else {
        sidebar.classList.toggle('collapsed');
      }
    });
  }

  if (overlay) {
    overlay.addEventListener('click', closeMobileSidebar);
  }

  // Currency formatting helper (Indian Rupees)
  window.formatINR = function (amount) {
    return window.oxyRs ? oxyRs(amount) : '₹' + Number(amount).toLocaleString('en-IN', { maximumFractionDigits: 0 });
  };

  // Confirm destructive actions
  document.querySelectorAll('[data-confirm]').forEach(function (el) {
    el.addEventListener('click', function (e) {
      if (!confirm(el.dataset.confirm || 'Are you sure?')) {
        e.preventDefault();
      }
    });
  });

  // Initialize all DataTables not already initialized
  if (typeof $.fn.DataTable !== 'undefined') {
    $('table.auto-datatable').DataTable({ pageLength: 25 });
  }

  // Highlight active nav
  var path = window.location.pathname;
  document.querySelectorAll('#sidebar .nav-link').forEach(function (link) {
    if (link.getAttribute('href') === path) {
      link.classList.add('active');
    }
  });
});

// "Pick This first" pop-up (2026-12-04, Pankaj): Stress Test and Final QC
// stop Fail / Complete on a tag the user hasn't assigned to themselves yet.
window.oxPickFirst = function () {
  var m = document.getElementById('oxPickFirstModal');
  if (!m) {
    m = document.createElement('div');
    m.className = 'modal fade'; m.id = 'oxPickFirstModal'; m.tabIndex = -1;
    m.innerHTML = '<div class="modal-dialog modal-dialog-centered"><div class="modal-content">' +
      '<div class="modal-header py-2"><h6 class="modal-title"><i class="bi bi-hand-index-thumb text-primary me-2"></i>Pick This tag first</h6>' +
      '<button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button></div>' +
      '<div class="modal-body">You haven’t assigned this tag to yourself. First click <strong>Pick This</strong>, then go ahead.</div>' +
      '<div class="modal-footer py-2"><button type="button" class="btn btn-sm btn-primary" data-bs-dismiss="modal">OK</button></div>' +
      '</div></div>';
    document.body.appendChild(m);
  }
  if (window.bootstrap) bootstrap.Modal.getOrCreateInstance(m).show(); else alert('First click Pick This, then go ahead.');
};

/* Card header titles, one style everywhere (2026-12-08, Pankaj).
   A title written straight inside .card-header (bare text) is wrapped in
   <span class="ch-title"> so CSS can size it like every other title
   (.mh-title, h5/h6, strong, .fw-semibold). Re-runs for cards added later. */
(function () {
  var TITLE = '.ch-title, .mh-title, :scope > :is(h5, h6, strong, .fw-semibold, .card-title), :scope > div:first-child > .fw-semibold:first-child';
  function wrap(root) {
    (root || document).querySelectorAll('.card > .card-header').forEach(function (h) {
      if (h.querySelector(TITLE)) return;
      for (var i = 0; i < h.childNodes.length; i++) {
        var n = h.childNodes[i];
        if (n.nodeType === 3 && n.textContent.trim()) {
          var s = document.createElement('span'); s.className = 'ch-title';
          h.insertBefore(s, n); s.appendChild(n); break;
        }
      }
    });
  }
  window.oxyWrapCardTitles = wrap;
  var queued = false;
  function start() {
    wrap();
    new MutationObserver(function () {
      if (queued) return; queued = true;
      requestAnimationFrame(function () { queued = false; wrap(); });
    }).observe(document.body, { childList: true, subtree: true });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
