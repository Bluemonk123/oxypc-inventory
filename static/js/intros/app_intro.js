/* Application intro tour (2026-12-08, Pankaj): 8 slides shown by the Feature
   Intro Modal (static/js/feature_intro.js) the first time a user logs in.
   Slides only — wiring lives in base.html. Mock screens are static markup. */
(function () {
  var ANAME = (window.OXY_BRAND || {}).assistant || 'OxyPC Assistant';   // White-label (2026-12-12)
  var LOGO = '<svg viewBox="8 10 56 56" aria-hidden="true"><path d="M21 41 V55 L36 62 L51 55 V41 L36 48Z M36 48 V62 M21 41 L11 37 M51 41 L61 37" fill="none" stroke="#fff" stroke-width="3.4" stroke-linejoin="round" stroke-linecap="round"/><path d="M36 15 Q38.4 24.6 48 27 Q38.4 29.4 36 39 Q33.6 29.4 24 27 Q33.6 24.6 36 15Z" fill="#ffc107"/></svg>';
  var SPARK = '<svg class="fi-sp" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="12" fill="#fff"/><circle cx="12" cy="12" r="10" fill="#5a0d8f"/><path d="M12 5.5 Q13.3 10.7 18.5 12 Q13.3 13.3 12 18.5 Q10.7 13.3 5.5 12 Q10.7 10.7 12 5.5Z" fill="#ffc107"/></svg>';
  function tile(c, label, val, sub, ic) { return '<div class="fi-tile" style="background:' + c + '"><span>' + label + '</span><b>' + val + '</b><small>' + sub + '</small><i class="bi ' + ic + '"></i></div>'; }
  function nav(ic, t, on) { return '<div class="fi-nav' + (on ? ' on' : '') + '"><i class="bi ' + ic + '"></i>' + t + '</div>'; }
  function stage(t, n, c) { return '<div class="fi-stage" style="--sc:' + c + '"><span>' + t + '</span><b>' + n + '</b></div>'; }
  function tr(a, b, c, pill, pc) { return '<div class="fi-tr"><span class="fi-link">' + a + '</span><span>' + b + '</span><span>' + c + '</span><span class="fi-pill ' + (pc || '') + '">' + pill + '</span></div>'; }
  function note(ic, c, t, s, time) { return '<div class="fi-note"><i class="bi ' + ic + '" style="background:' + c + '"></i><div><b>' + t + '</b><small>' + s + '</small></div><em>' + time + '</em></div>'; }

  window.OXY_APP_INTRO = [
    { title: 'Welcome to Inventory Lifecycle', text: 'One place to buy, check, repair and sell every device — with live numbers for the whole business.',
      points: ['Live stock and sales numbers', 'Every device tracked end to end', 'Works on desktop, tablet and phone'],
      visual: '<div class="fi-mk"><div class="fi-tiles">' + tile('#e8590c', 'In repair', '856', 'L1 → cosmetic', 'bi-tools') + tile('#129042', 'Ready for sale', '8,029', '76% of stock', 'bi-check2-circle') +
        tile('#5f3dc4', 'Sold this FY', '36,703', 'FY 2026-27', 'bi-cart3') + tile('#0b7fa0', 'Revenue this month', '₹6.20 Lk', 'devices + parts', 'bi-currency-rupee') + '</div></div>' },
    { title: 'Your menu, your work', text: 'The sidebar shows only the pages your role can open. Close it for more room — the logo always takes you home.',
      points: ['Menu matches your role', 'Collapse with the ☰ button', 'Logo opens your home page'],
      visual: '<div class="fi-mk fi-shell"><div class="fi-sb"><div class="fi-brand">' + LOGO + '<b>Inventory Lifecycle</b></div>' +
        '<div class="fi-sec">INVENTORY</div>' + nav('bi-grid', 'Admin Dashboard', 1) + nav('bi-box-seam', 'All Inventories') + nav('bi-truck', 'GRN &amp; LOT') +
        '<div class="fi-sec">REPAIR</div>' + nav('bi-wrench', 'L1/L2 Repair') + nav('bi-clipboard-check', 'Stress or QC') + '</div>' +
        '<div class="fi-main"><div class="fi-tb"><i class="bi bi-list"></i><b>Admin Dashboard</b></div><div class="fi-ph"></div><div class="fi-ph s"></div></div></div>' },
    { title: 'Scan or search any device', text: 'Scan a barcode or type a serial in the top bar to open any device — its stage, specs and full history.',
      points: ['Barcode scanner ready', 'Serial, tag or document number', 'Full history on one page'],
      visual: '<div class="fi-mk"><div class="fi-search"><i class="bi bi-upc-scan"></i><span>4484210526L0812</span><span class="fi-cur"></span></div>' +
        '<div class="fi-card fi-dev"><div class="fi-dev-h"><div><b>4484210526L0812</b><small>HP EliteBook x360 830 G7 · i5 · 8 GB · 256 GB</small></div><span class="fi-pill ok">Ready to Sale</span></div>' +
        '<div class="fi-hist"><span><i class="bi bi-circle-fill"></i>GRN received</span><span><i class="bi bi-circle-fill"></i>IQC passed</span><span><i class="bi bi-circle-fill"></i>L1 repair done</span><span class="now"><i class="bi bi-circle-fill"></i>Final QC passed</span></div></div></div>' },
    { title: 'Follow every device’s journey', text: 'Devices move stage by stage, from purchase to sale. Each team sees its own queue and moves devices on.',
      points: ['GRN → IQC → Repair → QC → Ready → Sold', 'Live count at every stage', 'Who did what, and when'],
      visual: '<div class="fi-mk"><div class="fi-card fi-pipe"><div class="fi-ch2"><i class="bi bi-broadcast"></i> LIVE STAGES</div><div class="fi-stages">' +
        stage('IQC', '1', '#6c757d') + stage('Stock In', '1474', '#6c757d') + stage('L1/L2', '722', '#e8590c') + stage('Stress/QC', '66', '#0b7fa0') +
        stage('Final QC', '93', '#5f3dc4') + stage('Ready', '8029', '#129042') + stage('Sold', '42763', '#343a40') + '</div></div>' +
        '<div class="fi-move"><span class="fi-pill">L1/L2</span><i class="bi bi-arrow-right"></i><span class="fi-pill">Stress/QC</span><i class="bi bi-arrow-right"></i><span class="fi-pill ok">Ready</span></div></div>' },
    { title: 'Tables that work for you', text: 'Every list has filters, a quick search and Export to Excel. Click a row to open it.',
      points: ['Filters and quick search', 'Export to Excel', 'Same look on every page'],
      visual: '<div class="fi-mk"><div class="fi-filters"><span>Entity: <b>All</b></span><span>Stage: <b>Ready</b></span><span>Grade: <b>A</b></span><em>Apply</em></div>' +
        '<div class="fi-card"><div class="fi-th"><span>TAG NUMBER</span><span>BRAND</span><span>MODEL</span><span>STATUS</span></div>' +
        tr('4484210526L0812', 'HP', 'EliteBook 830', 'Ready', 'ok') + tr('3430301125L0134', 'Dell', 'Latitude E5480', 'In Repair') + tr('ITEXS708876N', 'Lenovo', 'ThinkPad T480', 'Ready', 'ok') +
        '<div class="fi-tf"><span class="fi-xl"><i class="bi bi-download"></i> Export Excel</span><span class="fi-pg"><b>1</b>2 … 934</span></div></div></div>' },
    { title: 'Deals, accounts and approvals', text: 'Track buyers and suppliers, quotes, orders and payments. Items waiting for you show up with one-click actions.',
      points: ['Accounts with KYC', 'Quotes, POs and sales orders', 'Approve or verify in one click'],
      visual: '<div class="fi-mk"><div class="fi-card"><div class="fi-ch2"><i class="bi bi-person-check"></i> ACCOUNT KYC <span class="fi-cnt2">Pending - 2</span></div>' +
        '<div class="fi-ap"><div><b>Test Supplier</b><small>Supplier · Recycler</small></div><span class="fi-ok"><i class="bi bi-check2-circle"></i> Verify</span></div>' +
        '<div class="fi-ap"><div><b>' + ((window.OXY_BRAND || {}).company || 'OxyPC Computer Pvt Ltd') + '</b><small>Buyer · Online seller</small></div><span class="fi-ok"><i class="bi bi-check2-circle"></i> Verify</span></div></div>' +
        '<div class="fi-card fi-mt"><div class="fi-ch2"><i class="bi bi-receipt"></i> PURCHASE ORDER <span class="fi-cnt2">Pending - 7</span></div>' +
        '<div class="fi-ap"><div><b>PO-DEAL-1020260001</b><small>₹600 · Administrator</small></div><span class="fi-ok"><i class="bi bi-check2-circle"></i> Verify</span></div></div></div>' },
    { title: 'Stay on top of updates', text: 'The bell shows your alerts. Click one to read the full message. Raise a ticket when something is stuck, and track your attendance in one tap.',
      points: ['Alerts for your tasks', 'Raise Ticket from any page', 'My Attendance and profile'],
      visual: '<div class="fi-mk"><div class="fi-tbar"><span class="fi-rt">Raise Ticket</span><span class="fi-bell"><i class="bi bi-bell"></i><em>3</em></span></div>' +
        '<div class="fi-card fi-notes"><div class="fi-nh"><i class="bi bi-bell"></i> Alerts <span>3</span></div>' +
        note('bi-exclamation-octagon', '#dc3545', 'Large export by surya_tandon', 'surya_tandon downloaded the All Inventory export with 3,758 rows.', '2m') +
        note('bi-check2-circle', '#129042', 'Lot LOT-042 received', 'GRN is ready for IQC.', '1h') +
        note('bi-info-circle', '#0b7fa0', 'Ticket #128 replied', 'Battery part request has a new reply.', '3h') +
        '<div class="fi-nf">View all alerts <i class="bi bi-arrow-right"></i></div></div></div>' },
    { title: 'Ask ' + ANAME, text: 'Stuck? Click the assistant in the top bar and ask in plain words — it finds data, opens pages and exports lists.',
      points: ['Available 24/7', 'Finds tags, deals and documents', 'Respects your permissions'],
      visual: '<div class="fi-mk fi-chat"><div class="fi-chat-h">' + LOGO + '<div><b>' + ANAME + '</b><small>Available 24/7</small></div></div><div class="fi-chat-b">' +
        '<div class="fi-me">tags in ready for sale</div><div class="fi-bot">' + SPARK + '<div>Tags: <b>8,029</b> — Ready to Sale. Click one to go deeper.</div></div>' +
        '<div class="fi-me">my deals</div><div class="fi-bot">' + SPARK + '<div>You have <b>14 deals</b> · 3 open</div></div></div></div>' }
  ];
})();
