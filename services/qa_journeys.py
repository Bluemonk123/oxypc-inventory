"""QA › Journey Diagrams (2026-11-05): database diagrams + user journeys.

MODULES: one entry per module, in display order — its diagram SVG under
static/qa/journeys/ and its user journey (steps left to right).
COMBINED_PHASES: the single end-to-end journey; each phase lists
(module_key, step_index) pairs pointing into MODULES' steps.

Each step: (step, touchpoint, actions, outputs, data carried forward).
Generated from the app models at commit 7b2eda1; edit the text here.
Brought up to date 2026-12-13 (Final QC without hold, Pre-Sale QC, RMA Devices,
Internal Only sales, payment-first quotations, deal close / ReOpen, Ticket Board,
Care agent warranty message, installable app, Assistant, White-label).
"""

MODULES = [
    {"key": 'inv', "name": 'Inventory & Lots', "color": '#2F6DB5', "svg": 'inventory.svg', "steps": [
        ('Purchase lot', 'Stock Inwards › Lots › Add Lot', 'Create the lot from the supplier invoice; add line items (model, CPU, RAM, storage, qty)', 'Lot LOT-xxx with its line items', 'lots.id, lot_number, supplier_name, invoice_no, lot_line_items'),
        ('Goods receipt (GRN)', 'GRN › Add / Edit GRN', 'Check physical receipt against the invoice; upload invoice and e-way bill; vendor state sets tax', 'GRN linked to the lot', 'grn_imports.id, grn_number, invoice_number, quantity, location_id'),
        ('Tag devices', 'GRN Detail › Upload Tag / Stocked Tags', 'Create one barcode tag per unit and match it to the invoice', 'Device records, stage = IQC', 'devices.barcode, lot_id, lot_line_item_id, entity'),
        ('Store', 'Location Master / scan', 'Put the device on a rack or crate in a zone', 'Location log; device location set', 'devices.location_id, storage_locations.zone'),
        ('Move stock', 'Transfers / Buckets', 'Move devices between warehouses, stages or buckets; receiver validates', 'Transfer and validation records', 'stock_transfers.transfer_type, to_location_id, received_by'),
        ('Block or dispatch', 'Block Tags / Telecaller Dispatch', 'Block tags for a customer; approve telecaller dispatch requests', 'Block record; dispatch approved', 'block_id, customer_name, dispatch status'),
        ('Audit or scrap', 'Location Audit / Scrap for Sale', 'Scan-audit a zone; move unrecoverable units to scrap and sell them', 'Audit scans; scrap sale invoice', 'scan_status, scrap_id, sale_number'),
    ]},
    {"key": 'q', "name": 'Quality & Repair', "color": '#C9771E', "svg": 'quality.svg', "steps": [
        ('Incoming check (IQC)', 'OxyQC app / IQC page', 'Inspect power, BIOS, screen, keyboard, battery and body against the checklist', 'IQC inspection; device routed to L1/L2/L3 repair or Ready', 'iqc_inspections.device_id, all_ok, defect fields'),
        ('Estimate', 'Part Estimate', 'Estimate parts and labour for the lot', 'Estimate with part, checklist and open lines', 'part_estimates.lot_id, parts_total_cost, labour_cost, total_estimation'),
        ('Assign work', 'Production Manager', 'Create a work order for an engineer and stage', 'Work order WORK-ID', 'work_orders.work_id, barcode, stage, assigned_user_id'),
        ('Repair', 'Repair (L1 / L2 / L3)', 'Diagnose, fix, request parts', 'Repair job; part requests', 'repair_jobs.engineer_id, issue_description, resolution, part_requests.part_id'),
        ('Source missing parts', 'Part Sourcing', 'Raise a sourcing request when the part is out of stock', 'Sourcing request', 'part_sourcing_requests.qty_requested, status, source_deal_id'),
        ('Stress test', 'Stress test tool', 'Run a burn-in test', 'Test result with PDF report', 'stress_test_results.barcode, overall_status, pdf_path'),
        ('Final QC', 'Final QC Report', 'Score battery, screen, keyboard and body; set the grade; record Pass or Fail (Fail needs a reason)', 'Pass: straight to Ready to Sale · Fail: routed by reason (Hardware → L1/L2, Software → Stress, Cosmetic → Cosmetic Received)', 'qc_checks.total_score, result, grade; stage_movements'),
        # 2026-12-13: Pre-Sale QC and RMA Devices
        ('Pre-Sale QC', 'Pre-Sale QC page', 'Queue a tag for a last check before sale; Mark Complete with Pass or Fail; Start Again when needed', 'Tag at Ready to Sale + Showroom; Fail routed like Final QC', 'work_orders (Pre-Sale QC WorkID), result, fail_reason'),
        ('Repair a customer return', 'RMA Devices', 'Pick This on a returned tag, repair (Request to L3/L4 and back if needed), Replace with a stock tag, Mark Complete', 'Tag Ready on RMA; listed on Return Stock for payment and re-sale', 'devices.current_stage = rma, l1l2_status; returns.id'),
    ]},
    {"key": 'p', "name": 'Spare Parts', "color": '#3E8E41', "svg": 'parts.svg', "steps": [
        ('Parts master', 'Spare Parts', 'Maintain part codes, prices and minimum stock', 'Spare part record', 'spare_parts.part_code, unit_price, qty_in_stock'),
        ('Receive parts', 'Parts GRN', 'Receive purchased parts against the PO and invoice', 'Parts GRN with line items; stock up', 'parts_grn.grn_number, po_number, line part_id, qty'),
        ('Issue to repair', 'Part Requests (from Repair)', 'Issue a part to a device on a repair job', 'Consumption and ledger entry; stock down', 'spare_parts_consumption.device_id, repair_job_id, qty_used, total_cost'),
        ('Mark PNA / harvest', 'Device PNA', 'Mark parts not available or harvested on a device', 'PNA record until cleared', 'device_pna_parts.barcode, part_name, source, cleared_at'),
        ('Move RAM', 'RAM tracking', 'Move RAM from one device to another', 'RAM movement record', 'ram_tracking.device_id, destination_device_id, ram_gb'),
        ('Sell parts', 'Part Sale Requests / Part Sales', 'Request and sell parts to a buyer', 'Part sale invoice', 'part_sales.sale_number, qty, sale_unit_price'),
    ]},
    {"key": 'pr', "name": 'Products & Pricing', "color": '#7B4FB0', "svg": 'product.svg', "steps": [
        ('Hardware prices', 'Hardware page', 'Set RAM and storage prices', 'RAM / storage price list', 'hw_ram.ram_price, hw_storage.storage_price'),
        ('Product master', 'Product Master', 'Define each SKU (make, model, CPU, RAM, storage)', 'Product with 5-digit SKU', 'pm_products.sku, ram_id, storage_id'),
        ('New model request', 'Model Requests', 'Ask for a new model to be added; admin approves', 'Request, then product', 'model_requests.brand, model, cpu, status'),
        ('Price a list', 'Pricing Calculator (upload)', 'Upload a sheet; the app computes prices', 'Calculated price rows', 'pm_calc_uploads.id, pm_calc_rows.sku, price'),
        ('Competitor prices', 'Competitive Lists', 'Record competitor website prices per product', 'Competitor price records', 'pm_competitor_prices.product_id, list_id, price'),
        ('Market and P&L', 'Market Availability / Business P&L', 'Capture dealer stock from WhatsApp; adjust monthly P&L figures', 'Market rows; P&L overrides', 'market_availability.dealer_id, model; business_pl_overrides.revenue_override'),
    ]},
    {"key": 'crm', "name": 'CRM', "color": '#1F7A93', "svg": 'crm.svg', "steps": [   # updated 2026-11-11
        ('Create account', 'CRM Contacts › Add Account', 'Add a supplier or buyer with locations, persons, From Entity, Credit Days and team mapping', 'Account, status Inactive', 'crm_contacts.id, contact_type, from_entity, credit_days, gstin'),
        ('KYC and credit', 'Accounts Dashboard / Activity Board', 'Finance verifies KYC; the mapped AVP/VP or Team Leader verifies credit', 'Account becomes Active', 'kyc_verified, credit_verified, status'),
        ('Supplier deal', 'Supplier Deals › Stage Progress', 'Lead → Pricing Added → Contacted → Inspection (report on Activity Board) → Pricing Approval → Quote (L1 + L2) → Negotiations; finished stages move on by themselves', 'Supplier deal with steps and quotes', 'crm_sourcing_deals.deal_number, stage, expected_close_date, crm_sourcing_steps.step_key'),
        ('Purchase order', 'Generate PO · Accounts › Purchase Order card', 'Level 1 approval; Verify on Accounts or Issue on the PO page marks it Verified + Issued and the stage Done', 'PO verified and issued; deal at Payment', 'crm_purchase_orders.po_number, verified, status'),
        ('Customer deal and quote', 'Customer Deals / Quotes', 'Lead → Pricing → Screening → Pricing Approval → Quote with Level 1 and Level 2 (either order)', 'Customer deal with QT-DEAL quotes', 'crm_sales_opportunities.opp_number, crm_quotes.quote_number, status'),
        ('Sales order', 'Automatic on Quote L1 + L2 · Accounts › Sales Order card', 'Snapshot the quote as a Sales Order; Level 1 approval in Accounts', 'SO-xxx approved; deal at Payment', 'crm_sales_orders.so_number, quote_id, deal_id'),
        ('Payment in Accounts', 'Accounts › Supplier / Customer Payment card or page', 'Payment Level 1 request is Verified (Complete Payment: date, amount, UTR, mode, snapshot) or Rejected with a reason', 'Verified payment; Payment stage Done', 'supplier_payments / customer_receipts.amount, reference_no, verified; step payment_l1'),
        ('Pickup and close', 'CRM › Pickup Process · Close Deal', 'Assign to Inventory starts the pickup; move it step by step to Received / Handover; Won / Lost (can be set before Payment) and Close Deal; a ReOpen Request goes to CTO / CEO / VP / GM or Admin on the Activity Board', 'Pickup done; closed deal (or reopened at Quote)', 'step received_assign, pickup_status; deal stage won / lost; crm_deal_reopen_requests'),
        ('Leads and calls', 'Assign Leads / Telecalling', 'Call leads, log outcomes, set follow-ups', 'Lead calls; activities', 'crm_leads.lead_id, crm_lead_calls.outcome, followup_date'),
    ]},
    {"key": 's', "name": 'Sales & Dealers', "color": '#B24A6D', "svg": 'sales.svg', "steps": [
        ('Onboard dealer', 'Dealers', 'Add a dealer, link the CRM account, assign to a telecaller', 'Dealer DLR-xxx; assignment', 'dealers.dealer_code, crm_contact_id, dealer_assignments.assigned_to'),
        ('Call dealer', 'Dealer Calls', 'Log the call, items discussed and quote given', 'Call record', 'dealer_calls.call_outcome, quote_given'),
        ('Quote dealer', 'Telecaller Quotations', 'Quote with category lines and a Ship To card; payment first, then Pending at Manager for approval', 'QT-TELE quotation with Payment Status; printable once approved', 'dealer_quotations.quote_number, ship_*, items total'),
        ('Sell a tag', 'Ready to Sale › Sell / New Tag Sale', 'Sell a device; issue the Tax Invoice from the company entity (Dispatch From, Ship To); Internal Only for a sister company', 'Sale and invoice; device Sold (Internal Only: stage kept)', 'sales.sale_number, device_id, sale_price, invoice_no, ship_*, dispatch_*'),
        ('Orders and credit', 'Dealer Orders', 'Track dealer orders, dues and credit notes', 'Order; credit note', 'dealer_orders.order_number, due_amount; dealer_credit_notes.credit_number'),
        ('Rent', 'Rentals', 'Rent devices; receive returns; bill extra days', 'Rental record; return', 'rental_records.rental_number, rental_returns.daily_rate, outstanding_amount'),
        ('Process a return', 'Returns › Process Return', 'Receive a sale return (Internal or External tag); it lands on RMA Devices as Repair Pending; after repair, Verify Payment and Ready to Dispatch', 'Return record; re-sale copied from the original; Gate Pass → Return Complete', 'returns.sale_id, warranty_status, repair_cost, reentered_stage'),
    ]},
    {"key": 'tp', "name": 'Trade Partners', "color": '#A7801A', "svg": 'partner.svg', "steps": [
        ('Publish listing', 'Partner Admin › Listings', 'Publish a lot or devices for partners with a floor price', 'Listing with devices', 'partner_listings.listing_code, qty_total, partner_floor_config'),
        ('Choose dealers', 'Lot Dealer Visibility', 'Pick which dealers can see the lot', 'Visibility rows', 'lot_dealer_visibility.lot_id, dealer_id'),
        ('Log in and browse', 'Partner Portal (OTP login)', 'Dealer signs in and views listings', 'Login log; listing views', 'partner_login_logs.dealer_id, partner_listing_views.viewed_at'),
        ('Bid or book', 'Partner Portal', 'Place a bid, or book a quantity with a token amount', 'Bid; booking', 'partner_bids.bid_amount, partner_bookings.booking_number, token_total'),
        ('Mark winner', 'Partner Admin › Bids › Mark Won', 'Mark the winning bid; upload documents', 'Won bid; opens a Buyer Deal', 'partner_bids.status, won_by, partner_bid_documents.doc_type'),
        ('Pay', 'Partner Portal / Admin verify', 'Partner submits UTR or proof; admin verifies', 'Verified bid payment', 'partner_bid_payments.payment_utr, payment_amount, verified'),
    ]},
    {"key": 'c', "name": 'Care & Tickets', "color": '#2E7D6B', "svg": 'care.svg', "steps": [
        ('Warranty starts', 'On sale', 'Warranty is created for the sold device', 'Warranty record', 'care_warranties.device_id, sale_id, expiry_date'),
        ('Pair device', 'Care agent (Windows tray / Mac menu bar)', "Customer's device pairs once with a short-lived code, then uses its own rotated key; the agent shows a plain warranty message (active until …, ended, being set up, not found)", 'Device pairing; warranty message', 'care_device_pairings.serial_no, device_token, paired_at; care_warranties.expiry_date'),
        ('Raise support ticket', 'Care agent / Care admin', 'Customer raises a ticket; diagnostics are captured', 'Support ticket with diagnostic snapshot', 'care_support_tickets.ticket_number, category, priority'),
        ('Resolve', 'Care admin', 'Assign, update status, add notes', 'Ticket events; resolved ticket', 'care_ticket_events.old_status, new_status, actor_id'),
        ('Send offers', 'Care Offers', 'Push offers to paired devices', 'Offer deliveries', 'care_offers.target_type, care_offer_deliveries.delivery_status'),
        ('Staff tickets', 'Raise Ticket (top bar) → Ticket Board', 'Staff report an issue, feedback, feature or task with attachments; support replies or notes with Submit as Open / Pending / Hold / Solved; the requester answers from the alert', 'Ticket with conversation and activity log', 'tickets.ticket_id, status, ticket_group, priority, type'),
    ]},
    {"key": 'u', "name": 'Users & Access', "color": '#55566A', "svg": 'people.svg', "steps": [
        ('Create user', 'Admin › User Management', 'Add the user with role, manager, reports-to and entities (Primary + Additional); bulk change entities or deactivate', 'User account', 'users.username, role, manager_username, reports_to, entity, entities'),
        ('Set permissions', 'Admin › Permission Matrix', 'Set Enable, Pricing, Add, Edit, Delete, Upload, Export per module and role', 'Role permissions; custom roles', 'role_module_permissions.module, can_* flags'),
        ('Per-user grants', 'Admin › User Permissions', 'Grant one person an extra permission', 'User permission', 'user_permissions.permission, granted_by'),
        ('Sign in', 'Login page', 'User signs in; a new or reset user sets their own password first; a short feature tour shows what is new; idle sessions end after 12 h', 'Login log; own password set', 'login_logs.user_id, ip_address, timestamp; audit_logs'),
        ('Attendance', 'Attendance', 'After login (6:00 AM – 2:00 PM IST) the app asks to Submit Your Attendance; check out later; managers review Team Attendance', 'Attendance rows', 'attendance.check_in, check_out, status'),
        ('Install the app', 'Phone or desktop browser', 'Install Inventory Lifecycle as an app (PWA); an installed app shows “Update available” after a release and never asks to install again', 'Installed app; per-user installed mark', "app_settings key pwa_app:<username>"),
    ]},
    {"key": 'sy', "name": 'System & Settings', "color": '#7A6A45', "svg": 'system.svg', "steps": [
        ('Dropdown lists', 'Admin › Master Data', 'Maintain dropdown lists (zones, warehouses, payment modes...)', 'Master data values used by forms', 'master_data.category, value, is_active'),
        ('Company and terms', 'Company Settings / Terms & Conditions', 'Set billing entities and document terms', 'Companies; terms', 'companies.company_gstin; terms_conditions.term_type'),
        ('App settings', 'Admin settings', 'Feature flags, sidebar visibility, one-time migrations', 'App setting keys', 'app_settings.key, value'),
        ('Audit trail', 'Every add / edit / delete', 'Write an audit entry before the change', 'Audit log', 'audit_logs.user_id, action, table_name, old_value, new_value'),
        ('Notify and integrate', 'Notifications / Webhooks / API keys', 'Notify users; publish events to webhooks', 'Notifications; event log', 'notifications.user_id; event_log.event_type, payload'),
        ('WhatsApp', 'WhatsApp', 'Sessions, groups, broadcasts and messages to dealers', 'Messages; feeds market availability', 'whatsapp_messages.recipient_phone, dealer_id, reference_id'),
        ('Stock audit and costing', 'Audit Records / device costing', 'Count stock physically; track cost and age per device', 'Audit record; costing; aging', 'audit_records.physical_count; device_costing.total_cost; device_aging.days_in_stage'),
        ('QA / UAT', 'Product Management', 'Weekly requirements, test cases (with automated results), defects, UAT checks and releases kept current on every deploy', 'QA records', 'qa_requirements.req_code, qa_test_cases.tc_code, qa_test_executions.status'),
        ('Help assistant', 'OxyPC Assistant (sparkle button)', 'Ask how to do something or for live figures; follow-ups and linked answers; it learns from chats', 'Answer with links; question log with answer time', 'assistant_queries.question, answer_ms; assistant_learned'),
        ('White-label', 'Admin › White-label Settings', 'Company name, logo, system colours and e-mail layout used on every page, document and e-mail', 'Brand settings', "app_settings keys wl_*"),
    ]},
]

COMBINED_PHASES = [
    {"label": 'Setup', "name": 'Runs before and alongside everything', "steps": [('u', 0), ('u', 1), ('u', 2), ('u', 3), ('u', 4), ('u', 5), ('sy', 0), ('sy', 1), ('sy', 2), ('sy', 3), ('sy', 4), ('sy', 5), ('sy', 6), ('sy', 7), ('sy', 8), ('sy', 9)]},
    {"label": 'Phase 1', "name": 'Source the stock', "steps": [('crm', 0), ('crm', 1), ('crm', 2), ('crm', 3)]},
    {"label": 'Phase 2', "name": 'Receive and store', "steps": [('inv', 0), ('inv', 1), ('inv', 2), ('inv', 3)]},
    {"label": 'Phase 3', "name": 'Set up products', "steps": [('pr', 0), ('pr', 1), ('pr', 2)]},
    {"label": 'Phase 4', "name": 'Inspect, repair and QC', "steps": [('q', 0), ('q', 1), ('q', 2), ('q', 3), ('q', 4), ('p', 0), ('p', 1), ('p', 2), ('p', 3), ('p', 4), ('q', 5), ('q', 6), ('q', 7)]},
    {"label": 'Phase 5', "name": 'Handle stock', "steps": [('inv', 4), ('inv', 5), ('inv', 6)]},
    {"label": 'Phase 6', "name": 'Price the Ready stock', "steps": [('pr', 3), ('pr', 4), ('pr', 5)]},
    {"label": 'Phase 7', "name": 'Find buyers: leads and dealers', "steps": [('crm', 8), ('s', 0), ('s', 1), ('s', 2)]},
    {"label": 'Phase 8', "name": 'Sell through trade partners', "steps": [('tp', 0), ('tp', 1), ('tp', 2), ('tp', 3), ('tp', 4), ('tp', 5)]},
    {"label": 'Phase 9', "name": 'Sell: buyer deal to invoice', "steps": [('crm', 4), ('crm', 5), ('s', 3), ('s', 4), ('s', 5)]},
    {"label": 'Phase 10', "name": 'Payment, pickup and close', "steps": [('crm', 6), ('crm', 7)]},
    {"label": 'Phase 11', "name": 'After-sales', "steps": [('c', 0), ('c', 1), ('c', 2), ('c', 3), ('c', 4), ('c', 5), ('s', 6), ('q', 8), ('p', 5)]},
]


def module_map():
    return {m["key"]: m for m in MODULES}


def combined_columns():
    """Flatten COMBINED_PHASES into numbered columns for the combined table."""
    mm, cols, n = module_map(), [], 0
    for pi, ph in enumerate(COMBINED_PHASES):
        for j, (mk, si) in enumerate(ph["steps"]):
            n += 1
            m = mm[mk]
            cols.append({"n": n, "phase": pi, "first": j == 0, "module": m["name"],
                         "color": m["color"], "step": m["steps"][si]})
    return cols
