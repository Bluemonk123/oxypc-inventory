/* Short amounts on screen (2026-12-06, Pankaj) — same rule as the Jinja
   | amt filter (utils/amounts.py): above 99,999 an amount shows as
   NN.NN Lk (lakh), NN.NN Cr (crore) or NN.NN Ar (arab = 100 crore); smaller
   amounts keep the Indian grouping. Documents, prints and exports keep the
   full value — never use this for them, or for input values.
   oxyAmt(123456) -> "1.23 Lk"; oxyAmt(950.5, 2) -> "950.50";
   oxyAmtFull(123456) -> "1,23,456" (for a hover title). */
(function () {
  function full(n, dec) {
    dec = dec == null ? 0 : dec;
    return Number(n).toLocaleString('en-IN', { minimumFractionDigits: dec, maximumFractionDigits: dec });
  }
  function amt(n, dec) {
    n = Number(n);
    if (!isFinite(n)) n = 0;
    var a = Math.abs(n);
    if (a < 100000) return full(n, dec);
    var units = [[1e5, 'Lk'], [1e7, 'Cr'], [1e9, 'Ar']];
    var i = a >= 1e9 ? 2 : a >= 1e7 ? 1 : 0;
    var v = Math.round(a / units[i][0] * 100) / 100;
    if (v >= 100 && i < 2) { i++; v = Math.round(a / units[i][0] * 100) / 100; }   // 99.999 Lk -> 1.00 Cr
    return (n < 0 ? '-' : '') + v.toFixed(2) + ' ' + units[i][1];
  }
  window.oxyAmt = amt;
  window.oxyAmtFull = full;
  window.oxyRs = function (n, dec) { return '₹' + amt(n, dec); };   // "₹1.23 Lk"
  // HTML form for table cells: shows the short amount but keeps the full
  // figure as the cell's text, so in-page Excel/CSV exports, search and
  // sorting still read 1,23,456 (same markup as the Jinja | amt filter).
  function html(n, dec) {
    var s = amt(n, dec), f = full(n, dec);
    return s === f ? s : '<span class="oxy-amt" data-s="' + s + '" title="' + f + '"><span class="oxy-amt-f">' + f + '</span></span>';
  }
  window.oxyAmtHtml = html;
  window.oxyRsHtml = function (n, dec) { return '₹' + html(n, dec); };
})();
