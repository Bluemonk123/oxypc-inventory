/* Download PDF button on printed documents (2026-12-15, Pankaj).
   Saves every .page of the document (invoice, Annexure, terms) as one A4 PDF
   named after the page title. Uses static/vendor/html2pdf (MIT). */
(function () {
  'use strict';
  function go(btn) {
    if (!window.html2pdf) { window.print(); return; }
    var label = btn.innerHTML;
    btn.disabled = true; btn.textContent = 'Preparing PDF…';
    var sheets = [];
    document.querySelectorAll('.page').forEach(function (p) {
      var c = p.cloneNode(true);
      c.style.margin = '0'; c.style.boxShadow = 'none';
      // Exactly one A4 sheet each (doc-paginate.js already cut them to size).
      c.style.height = '1122px'; c.style.minHeight = '0'; c.style.overflow = 'hidden';
      // The background waves are SVG with gradients, which the PDF renderer
      // draws wrongly; swap each for a picture of itself.
      var origs = p.querySelectorAll('svg.deco');
      c.querySelectorAll('svg.deco').forEach(function (svg, k) {
        var x = svg.cloneNode(true);
        x.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
        var r = origs[k].getBoundingClientRect();
        x.setAttribute('width', r.width); x.setAttribute('height', r.height);
        var img = new Image();
        img.className = svg.getAttribute('class');
        img.style.width = r.width + 'px'; img.style.height = r.height + 'px';
        img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(x.outerHTML);
        svg.replaceWith(img);
      });
      sheets.push(c);
    });
    var name = (document.title || 'document').replace(/[^\w .-]+/g, '_') + '.pdf';
    var opt = {
      margin: 0, filename: name,
      image: { type: 'jpeg', quality: 0.92 },
      html2canvas: { scale: 2, useCORS: true, backgroundColor: '#ffffff' },
      jsPDF: { unit: 'px', format: [794, 1123], orientation: 'portrait', hotfixes: ['px_scaling'] },
    };
    // One sheet at a time (2026-12-15): drawing a long invoice as one picture
    // went past the browser's largest canvas and saved blank pages.
    function step(i) { btn.textContent = 'Preparing PDF… ' + i + '/' + sheets.length; }
    step(1);
    var w = window.html2pdf().set(opt).from(sheets[0]).toPdf();
    sheets.slice(1).forEach(function (sh, k) {
      w = w.get('pdf').then(function (pdf) { step(k + 2); pdf.addPage([794, 1123], 'portrait'); })
           .from(sh).toContainer().toCanvas().toPdf();
    });
    w.save().then(function () {
      btn.disabled = false; btn.innerHTML = label;
    }, function () { btn.disabled = false; btn.innerHTML = label; window.print(); });
  }
  document.addEventListener('click', function (e) {
    var b = e.target.closest && e.target.closest('#dlPdf');
    if (b) { e.preventDefault(); go(b); }
  });
})();
