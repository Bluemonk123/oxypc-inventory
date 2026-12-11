/* Models: Card | Table switch (2026-12-09, Pankaj).
   On every page with Model Cards (All Inventories, Ready for Sale Tags / Lots)
   the "Models" tab shows either the model cards or the model table. A small
   Card | Table switch sits right after the yellow count badge in both headers;
   the choice is remembered in this browser. The table keeps its own pane and
   (hidden) tab, so nothing in its scripts changes. */
(function () {
  var PAIRS = [['#invCardsTab', '#invModelTab'], ['#readyModelCardsPane', '#readyModelSumPane'],
               ['#asIsModelCardsPane', '#asIsModelSumPane']];
  var KEY = 'oxy_model_view';
  function pref() { try { return localStorage.getItem(KEY) === 'table' ? 'table' : 'card'; } catch (e) { return 'card'; } }
  function save(v) { try { localStorage.setItem(KEY, v); } catch (e) {} }

  function init(pair) {
    var cardBtn = document.querySelector('[data-bs-toggle="tab"][data-bs-target="' + pair[0] + '"]');
    var tableBtn = document.querySelector('[data-bs-toggle="tab"][data-bs-target="' + pair[1] + '"]');
    var cardPane = document.querySelector(pair[0]), tablePane = document.querySelector(pair[1]);
    if (!cardBtn || !tableBtn || !cardPane || !tablePane || !window.bootstrap) return;
    var li = tableBtn.closest('li'); if (li) li.classList.add('d-none');   // one "Models" tab
    var switches = [];

    function sync(view) {   // tab looks active for either view; both switches show the view
      switches = switches.filter(function (s) { return s.isConnected; });
      switches.forEach(function (s) {
        s.querySelectorAll('[data-view]').forEach(function (o) {
          var on = o.dataset.view === view; o.classList.toggle('on', on); o.setAttribute('aria-pressed', on ? 'true' : 'false');
        });
      });
    }
    function show(view) {
      save(view);
      // the Models tab is marked active while the table shows; Bootstrap skips
      // show() on an already-active tab, so clear that mark first
      if (view === 'card' && tablePane.classList.contains('active')) cardBtn.classList.remove('active');
      bootstrap.Tab.getOrCreateInstance(view === 'table' ? tableBtn : cardBtn).show();
    }
    function make() {
      var s = document.createElement('div');
      s.className = 'mv-seg'; s.setAttribute('role', 'group'); s.setAttribute('aria-label', 'Card or Table view');
      s.innerHTML = '<button type="button" class="mv-o" data-view="card" title="Card view">Card</button>' +
                    '<button type="button" class="mv-o" data-view="table" title="Table view">Table</button>';
      s.addEventListener('click', function (e) { var o = e.target.closest('[data-view]'); if (o) show(o.dataset.view); });
      switches.push(s); return s;
    }
    function place(pane) {   // after the title now; settle() moves it next to the yellow count badge
      var hdr = pane.querySelector('.card-header'); if (!hdr) return;
      var s = make(), t = hdr.querySelector('.fw-semibold, strong');
      if (t) t.insertAdjacentElement('afterend', s); else hdr.insertAdjacentElement('afterbegin', s);
      settle(pane);
      sync(tablePane.classList.contains('active') ? 'table' : 'card');
    }
    place(cardPane); place(tablePane);
    // a table's count badge can appear only when its tab is first shown: move the switch next to it then
    function settle(pane) {
      var hdr = pane.querySelector('.card-header');
      if (hdr && !hdr.querySelector('.mv-seg')) {   // the table's script can rebuild its header: put the switch back
        var t = hdr.querySelector('.fw-semibold, strong'), n = make();
        if (t) t.insertAdjacentElement('afterend', n); else hdr.insertAdjacentElement('afterbegin', n);
        sync(tablePane.classList.contains('active') ? 'table' : 'card');
      }
      var sw = hdr && hdr.querySelector('.mv-seg');
      var badge = hdr && hdr.querySelector('.badge.bg-warning, .badge.text-bg-warning');
      var anchor = badge && (badge.closest('.dataTables_info, .mh-count') || badge);   // a table's badge sits in a fixed-width info box
      if (sw && anchor && anchor.nextElementSibling !== sw) anchor.insertAdjacentElement('afterend', sw);
    }
    [300, 1000, 2500].forEach(function (ms) { setTimeout(function () { settle(cardPane); settle(tablePane); }, ms); });

    // Clicking the "Models" tab opens the remembered view.
    cardBtn.addEventListener('click', function (e) {
      if (pref() === 'table' && !tablePane.classList.contains('active')) { e.preventDefault(); e.stopImmediatePropagation(); show('table'); }
    }, true);
    var nav = cardBtn.closest('.nav');
    (nav || document).addEventListener('shown.bs.tab', function (e) {
      var t = e.target.getAttribute('data-bs-target');
      if (t === pair[1]) { cardBtn.classList.add('active'); cardBtn.setAttribute('aria-selected', 'true'); sync('table');
        [50, 400, 1200].forEach(function (ms) { setTimeout(function () { settle(tablePane); }, ms); }); }
      else if (t === pair[0]) { sync('card'); }
      else { cardBtn.classList.remove('active'); cardBtn.setAttribute('aria-selected', 'false'); }
    });
    if (tablePane.classList.contains('active')) cardBtn.classList.add('active');

    // Models tab first (2026-12-09, Pankaj): for non-floor roles (body
    // data-models-first, templates_config.models_first) the Models tab moves to
    // the front and opens on load, unless this browser tab already remembers
    // another tab of the page (All Inventories keeps the last-open tab).
    // Not where the page hides its tab bar (Pre-Sale QC reuses Ready for Sale's
    // page with the tabs hidden: it must stay on its Tags table, 2026-12-11).
    var bar = cardBtn.closest('ul');
    if (document.body.dataset.modelsFirst === '1' && !(bar && bar.closest('.d-none'))) {
      var myLi = cardBtn.closest('li'), ul = myLi && myLi.parentElement;
      if (ul && ul.firstElementChild !== myLi) ul.insertBefore(myLi, ul.firstElementChild);
      // The remembered tab (All Inventories) only counts when the page reloads
      // itself — a filter Apply / an action on the same page; opening the page
      // from the menu or a link always lands on Models.
      var samePage = false;
      try { samePage = !!document.referrer && new URL(document.referrer).pathname === location.pathname; } catch (e) {}
      try { var nav = performance.getEntriesByType('navigation')[0]; if (nav && nav.type === 'reload') samePage = true; } catch (e) {}
      var remembered = null;
      if (samePage && pair[0] === '#invCardsTab') { try { remembered = sessionStorage.getItem('devicesInvTab'); } catch (e) {} }
      if (!remembered) show(pref());
      else if (remembered !== pair[0] && remembered !== pair[1]) {
        var rb = document.querySelector('[data-bs-toggle="tab"][data-bs-target="' + remembered + '"]');
        if (rb) bootstrap.Tab.getOrCreateInstance(rb).show();
      }
    }
  }
  function start() { PAIRS.forEach(init); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
