/* Inventory Lifecycle app start (2026-12-09, Pankaj).
   The installed app opens /app-start (manifest start_url). Android keeps its own
   splash until this page has painted; the old 0.2 s meta refresh left before
   that, so the splash covered everything and this loading screen never showed.
   Now: wait until this page has painted, then open the app — the browser keeps
   this screen up while the next page loads. */
(function () {
  var gone = false;
  function go() { if (gone) return; gone = true; location.replace('/'); }
  function afterPaint() { requestAnimationFrame(function () { requestAnimationFrame(function () { setTimeout(go, 350); }); }); }
  if (document.readyState === 'complete') afterPaint(); else window.addEventListener('load', afterPaint);
  setTimeout(go, 4000);   // safety net
})();
