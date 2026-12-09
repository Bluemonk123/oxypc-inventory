/* Card-header table search (2026-12-09, Pankaj): clicked, the box widens to
   260px over the filters beside it without moving them (a negative margin keeps
   its old footprint); it shrinks back when focus leaves. Desktop only. */
(function () {
  var wide = window.matchMedia('(min-width: 1180px)');
  document.addEventListener('focusin', function (e) {
    var i = e.target;
    if (!wide.matches || !i.matches || !i.matches('.card-header input.gtable-search-input')) return;
    var w = i.offsetWidth;
    if (w >= 255) return;
    i.style.setProperty('--gtsw', w + 'px');
    i.classList.add('gt-sw-open');
  });
  document.addEventListener('focusout', function (e) {
    var i = e.target;
    if (i.classList && i.classList.contains('gt-sw-open')) { i.classList.remove('gt-sw-open'); i.style.removeProperty('--gtsw'); }
  });
})();
