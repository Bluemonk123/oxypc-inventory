/* Card-header table search (2026-12-09, Pankaj): clicked, the box widens to
   260px over the filters beside it without moving them (a negative margin keeps
   its old footprint); it shrinks back when focus leaves. Desktop only.
   With empty room in the header (2026-12-23) it takes that room instead, so the
   row count beside it stays in view while typing. */
(function () {
  var wide = window.matchMedia('(min-width: 1180px)');
  function room(i) {          // free px between the title / search group and what follows it
    var h = i.closest('.card-header'), left = i.closest('.gt-hdr-left');
    if (!h || !left || left.parentNode !== h) return 0;
    var a = left.getBoundingClientRect(), edge = h.getBoundingClientRect().right - 16;
    for (var n = left.nextElementSibling; n; n = n.nextElementSibling) {
      var r = n.getBoundingClientRect();
      if (r.width && r.height && r.top < a.bottom && r.bottom > a.top) edge = Math.min(edge, r.left);
    }
    var last = left; while (last.lastElementChild && last.lastElementChild.offsetWidth) last = last.lastElementChild;
    return edge - Math.max(a.left, last.getBoundingClientRect().right);
  }
  document.addEventListener('focusin', function (e) {
    var i = e.target;
    if (!wide.matches || !i.matches || !i.matches('.card-header input.gtable-search-input')) return;
    var w = i.offsetWidth;
    if (w >= 255) return;
    i.style.setProperty('--gtsw', (room(i) >= 260 - w + 12 ? 260 : w) + 'px');
    i.classList.add('gt-sw-open');
  });
  document.addEventListener('focusout', function (e) {
    var i = e.target;
    if (i.classList && i.classList.contains('gt-sw-open')) { i.classList.remove('gt-sw-open'); i.style.removeProperty('--gtsw'); }
  });
})();
