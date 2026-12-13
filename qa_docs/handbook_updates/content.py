"""What changed between the 6 Nov 2026 handbook and 13 Dec 2026, per document.

Written from the commit history (qa_docs/changelog.txt and the commit
messages) and checked against the code on 13 Dec 2026. build.py turns each
entry into "Update" pages appended to that document's PDF.

Each document: list of sections; a section is (heading, intro, items) where
items is either a list of strings (bullets) or {"cols": [...], "rows": [[...]]}
(a table).
"""

AS_OF = "13 Dec 2026"
SINCE = "6 Nov 2026"

STAGES_NOW = ("GRN, IQC, Stock In, L1, L2, L3/L4, RMA Devices, TRC Production, Stress Test, Cosmetic "
              "Received, Cleaning, Putty, Dry Sanding, Masking, Painting, Water Sanding, Cosmetic Completed, "
              "Final QC (+ two retired hold stages kept for old tags), Ready to Sale, Sold, Returned (unused), "
              "Scrapped, Scrap for Sale, On Rent")

DOCS = {
    # ───────────────────────────────────────────────────────────── 01
    "01": {
        "title": "Product Overview",
        "sections": [
            ("At a glance", f"About 125 changes went live between {SINCE} and {AS_OF}. The biggest ones for the business:", [
                "Customer returns are now repaired on their own queue, RMA Devices, and the RMA engineer handles replacements.",
                "Final QC moves a tag on at once (Pass to Ready to Sale, Fail by its reason), with no hold step; Pre-Sale QC became a full queue with Start Again.",
                "Internal Only sales between sister companies; ReGRN keeps every tag's stage, Sold included.",
                "CRM: deals can be Won / Lost before payment and closed; a closed deal can be reopened only with a senior approval; quotations gained Products / Services / Solutions lines, Ship To and the Line Item Master; telecaller quotations are payment-first; Dealer Leads and Telecaller End Users.",
                "New documents in the Tax Invoice layout (invoices, challans, rental papers, quotations, PO, SO).",
                "Support: Ticket Board helpdesk, replies from alerts, and a Care agent for customers (Windows and Mac, packaged but not yet built) with a plain warranty message.",
                "OxyPC Assistant: a built-in help chat that answers how-to and live-data questions within each user's permissions and learns from chats.",
                "The app can be installed on phones (no app store), with an update prompt after each release.",
                "White-label settings: company, brand, logos, colours and e-mail layout for another company's server.",
                "A2 design, dark theme, phone and tablet layouts, and shared micro-interactions; most slow pages are several times faster.",
            ]),
            ("Key findings: where they stand on " + AS_OF, "The 6 Nov list, re-checked against the code. Items not listed were not re-checked.", {
                "cols": ["#", "Finding (6 Nov)", "Now", "Where"],
                "rows": [
                    ["S1", "Uploaded files served with no login check", "Fixed — /uploads needs a signed-in user", "utils/protected_uploads.py"],
                    ["S2", "Page permissions default to allowed for custom roles", "Still open — a module never configured is allowed (new modules are added off by default)", "models/role_permissions.py has_perm"],
                    ["S3", "Default secrets in code and seed scripts", "Mostly fixed — no secret in source (5 Dec), setup_db no longer sets an admin password (12 Dec); one old UAT script still names a default password", "run_uat_excel.py"],
                    ["S5", "CSV exports include prices when Pricing is off", "Fixed — page exports drop price columns without Pricing Export (6 Dec)", "static/js export helpers"],
                    ["D1", "App, database and backups on one server", "Improved — nightly backups are encrypted and can be copied off the server (rclone); setting the remote is a server step", "deploy/oxypc-backup.sh"],
                    ["D2", "Dumps made without --clean, so a restore may fail", "Addressed — a monthly restore check restores the newest backup into a throwaway database and counts key tables", "deploy/oxypc-restore-test.sh"],
                    ["P5", "The returned stage is never used", "Still true — a return goes Stock In → RMA Devices", "routers/sales.py process return"],
                    ["F2", "GST invoice", "Built — Tax Invoice layout with per-line GST, Dispatch From and Ship To (10 Dec)", "templates/sales documents"],
                    ["F3", "Rentals", "Built — rentals, returnables, rental returns, Active / Due / Overdue tiles", "routers/rentals.py"],
                    ["F4", "Staging server", "Built — production deploys from the staging branch; staging (main) never sends e-mail and shows a banner", "deploy/, OXYPC_STAGING"],
                    ["F5", "Automated tests with no CI", "Partly — results of a full run can now show on Product Management › Test Cases; still no CI job", "_gen_qa_test_results.py"],
                ],
            }),
            ("Roadmap: delivered since " + SINCE, None, [
                "Delivered: RMA Devices, Pre-Sale QC flow, Internal Only sales, Line Item Master, Dealer Leads, deal close / ReOpen, Ticket Board, Care agent warranty message, OxyPC Assistant, installable app, White-label, Data Security Checklist items (except MFA for everyone), Docker backups and restore test.",
                "Still to do (from the code): CI for the automated tests; build and sign the Care agent installers; decide the default for never-configured custom-role permissions (S2); MFA for every admin.",
            ]),
        ],
    },
    # ───────────────────────────────────────────────────────────── 02
    "02": {
        "title": "Business Requirements (BRD)",
        "sections": [
            ("Business rules that changed", f"Rules the app now enforces that differ from the {SINCE} BRD:", {
                "cols": ["Area", "Rule now", "Since"],
                "rows": [
                    ["Final QC", "Pass moves the tag straight to Ready to Sale; Fail (reason required) routes it — Hardware → L1/L2 (or TRC Production), Software → Stress Test, Cosmetic → Cosmetic Received. No manual Move from a hold.", "16 Nov"],
                    ["Pre-Sale QC", "Adding a tag from any stage moves it to Ready to Sale + Showroom; Mark Complete needs Pass or Fail; a Fail routes like Final QC; Start Again resets a completed tag. Old completions with no result count as Pass.", "23 Nov – 11 Dec"],
                    ["Customer returns", "Internal / External returns land on RMA Devices as Repair Pending (unassigned). Warranty applies only when it was picked on the sale. Credit Note returns stay Sold and live on the Credit Note page.", "27 Nov"],
                    ["Replacement", "Only on RMA Devices: the customer's tag goes to IQC; a stock tag is re-sold at ₹0 with the customer's return and charges.", "27 Nov"],
                    ["Internal Only sale", "Sister-company sale: sale and invoice saved, tag keeps its stage, no warranty, not on Gate Pass / Sales Coordinator; a repeat internal sale from the same entity needs a ReGRN.", "18 Nov"],
                    ["ReGRN", "Every tag keeps its stage, Sold included; Change location optional; repair-line tags keep TRC; Correction tick removes a tag from earlier GRNs' Stocked count.", "18 Nov – 4 Dec"],
                    ["Location ↔ stage", "Any repair stage (incl. RMA) puts the tag on TRC Floor; moving a tag to a Showroom location sets Ready to Sale (Scrap for Sale keeps its stage, grade Scrap).", "4–6 Dec"],
                    ["Change Stage", "Only Admin, Inventory Manager and Production Manager may change stages from the top bar.", "11 Dec"],
                    ["Deals", "Won / Lost can be set before Payment; Close Deal ends a deal; ReOpen needs CTO / CEO / VP / GM or Admin approval on the Activity Board and returns the deal to Quote.", "7–9 Dec"],
                    ["Quotations", "CRM lines are Products / Services / Solutions from the Line Item Master; Expected Close Date replaces Valid Until; Ship To on quotes, sales and rentals. Telecaller quotations: payment first, then Pending at Manager.", "7–10 Dec"],
                    ["Users", "A user can belong to several entities (Primary + Additional); new or reset users set their own password at first login; a deactivated user is logged out on the next click.", "17 Nov – 8 Dec"],
                    ["Attendance", "Working hours 9 AM – 6 PM (present till 1 PM, half day after, absent after 6 PM); after login between 6 AM and 2 PM the app asks Submit Your Attendance.", "1–2 Dec"],
                    ["Sales person", "Sales Person is taken only from the sale (New Sale / Tag Sale) and linked to users; TeleSales dashboards count by those users and their teams.", "12–19 Nov"],
                ],
            }),
            ("New features in scope", None, [
                "RMA Devices queue; Pre-Sale QC queue; Sales Coordinator page (coordinators' tags, report).",
                "Line Item Master (Products / Services / Solutions with owner and manager); deal GTM and OEM.",
                "Dealer Leads (LD-TELE numbers) and Telecaller End Users; Dealer Management overhaul (capacity, brands, follow-ups, zones).",
                "Ticket Board helpdesk; replies from alerts; Care agent warranty message.",
                "OxyPC Assistant; installable app; White-label settings; Software Terms pages; Feature Intro tours.",
                "Documents in the Tax Invoice layout; Adapter Included on sales; Dispatch From locations.",
            ]),
        ],
    },
    # ───────────────────────────────────────────────────────────── 03
    "03": {
        "title": "Personas & Journeys",
        "sections": [
            ("How a device moves now", "The stage list in the code (models/device.py DeviceStage): " + STAGES_NOW + ".", [
                "New stage RMA Devices (27 Nov): customer returns are repaired here, with a round trip to L3/L4 when needed.",
                "Final QC no longer parks a tag in Pass / Fail Hold; the two hold stages stay only for tags left there before 16 Nov.",
                "Pre-Sale QC is a WorkID queue on top of Ready to Sale, not a stage.",
            ]),
            ("Journeys that changed, by role", None, {
                "cols": ["Role", "What is different for them"],
                "rows": [
                    ["L1/L2 / RMA engineer", "Pick This first; side panel with Parts Consumption; Mark Ready / Send to L3/L4 / Replace This / Send to Scrap; RMA queue for customer returns; faster queue pages."],
                    ["L3/L4 engineer", "Scrap is always Normal Scrap; a Customer Return badge; Mark Complete returns customer returns to RMA Devices."],
                    ["QC inspector", "Final QC Pass / Fail moves the tag at once; Pre-Sale QC Pass / Fail with Start Again."],
                    ["Production Manager", "Tags Returned tile counts RMA Devices; can use Change Stage; WorkID Status data view and Team Productivity export."],
                    ["Inventory Manager", "Return Stock with return stage filter; ReGRN with optional location and Correction; Physical Audit scan reports; Data Fixes cards."],
                    ["Sales / Sales Coordinator", "Ready for Sale page filter and Models (Card or Table); Internal Only sales; Sales Coordinator page for showroom tags."],
                    ["Telecaller / TeleSales manager", "Dealer Management overhaul, Dealer Leads, End Users, payment-first quotations, Sales Account Manager switcher on the TeleSales Dashboard."],
                    ["CRM / Accounts", "Account and Dealer pages redesigned; Won / Lost before payment, Close Deal, ReOpen requests; Line Item Master quotations; payments verified on the Accounts Dashboard."],
                    ["Support", "Ticket Board (categories, conversation, internal notes, Submit as status); Care agent tickets from customers."],
                    ["Every user", "Assistant chat, installable app, first-login password, attendance prompt, alerts dropdown, Overdue & Pending alarm, dark theme, phone layout."],
                ],
            }),
            ("Where to see the detail", None, [
                "Product Management › UX Journeys › Workflows (Stage Flows and Flow 1–5) and User Journeys were brought up to date on " + AS_OF + ".",
            ]),
        ],
    },
    # ───────────────────────────────────────────────────────────── 04
    "04": {
        "title": "Permission & Security Rules",
        "sections": [
            ("Security work since " + SINCE, "Data Security Checklist (VAPT / DPDP readiness) items now in the code:", [
                "Browser security policy enforced: no inline handlers (data-on-* via static/js/csp-actions.js), a nonce on every inline script; OXYPC_CSP_ENFORCE=0 is the emergency switch.",
                "Security headers; documentation pages off by default; clean logs; Aadhaar masked; outbound-URL guard.",
                "Uploads: 25 MB limit and an allowed-type list on every upload (utils/upload_guard.py); risky files served as downloads; uploaded files only for signed-in users.",
                "Sessions: logout really ends the session; Secure cookies and HSTS on HTTPS; idle logout after 12 hours (OXYPC_IDLE_MINUTES; it was 30 minutes from 29 Nov to 7 Dec — the checklist target is 30); a deactivated user is sent to login on the next request.",
                "Passwords: password rule; new and reset users set their own password at first login; optional 2-Step Login per role.",
                "No secret in source: the database URL must be set; missing keys become random values; setup_db sets no default admin password.",
                "Pinned dependencies and a pip-audit workflow on every push; a probe script for exposed files; a database least-privilege script.",
                "E-mail settings stored in the database with the password encrypted by the server's key; staging never sends e-mail.",
            ]),
            ("Permission Matrix", None, {
                "cols": ["Topic", "Now"],
                "rows": [
                    ["Write and export routes", "729 routes mapped in auth/route_actions.py: 560 gated by (module, action), 169 deliberately not gated; the scan must report 0 unmapped, 0 stale, 0 bad before a push."],
                    ["New modules (off by default)", "RMA Devices, Line Item Master, Telecaller End Users, Telecaller Lead, Software Terms, Ticket Board; Product Management pages need an explicit row."],
                    ["Change Stage", "Server allows only Admin, Inventory Manager and Production Manager (11 Dec)."],
                    ["Assistant", "Answers with the same Permission Matrix as the pages: own records for users, team for Group Config managers, everything for admin; read-only; exports audited."],
                    ["Entities", "Users can hold several entities; lists and WorkID cards follow the signed-in user's entities."],
                    ["Never-configured modules", "Still allowed for a custom role that has no row for them (finding S2) — decide the default."],
                ],
            }),
        ],
    },
    # ───────────────────────────────────────────────────────────── 05
    "05": {
        "title": "Technical Architecture",
        "sections": [
            ("Tables not in the 6 Nov diagrams", "The data model has 170 tables; the diagrams drawn in early November showed 156. The Database Diagram pictures are now rebuilt from the models (qa_docs/db_diagram/build_db_diagrams.py).", {
                "cols": ["Table", "Module", "What it holds"],
                "rows": [
                    ["iqc_snapshots", "Quality", "NEW / TRC / SOLD IQC copies for IQC Compare"],
                    ["notes_history", "System", "Every note kept as history"],
                    ["line_item_master", "Products", "Product / Service / Solution names with category, owner, manager"],
                    ["crm_deal_reopen_requests", "CRM", "ReOpen requests and their decisions"],
                    ["crm_contact_kyc_items", "CRM", "Per-document KYC (GSTIN, PAN, bank cheque, MSME, directors, vendor form): pending / verified / rejected"],
                    ["dealer_leads", "Sales", "LD-TELE leads linked to telecaller quotations"],
                    ["telecaller_end_users", "Sales", "End-user customers of telecalling"],
                    ["dispatch_locations", "System", "Dispatch From addresses on documents"],
                    ["ticket_messages / ticket_attachments / ticket_macros", "Care & Tickets", "Ticket Board conversation, files and saved replies"],
                    ["partner_notifications", "Trade Partners", "Partner portal alerts: booking approved, bid won / lost, SO / PO attached, payment verified"],
                    ["assistant_queries / assistant_learned", "System", "Assistant questions (with answer time) and learned words"],
                ],
            }),
            ("New building blocks", None, [
                "Shared motion system: static/css/motion.css + static/js/motion.js (window.oxyMotion), all off under prefers-reduced-motion.",
                "Global Table: loading rows for tables that fetch, select-all that skips disabled rows, stage-change flip / slide-out (window.gtStageChanged), rows sent as data on queue pages.",
                "Installable app: manifest and icons (static/app/), no-cache service worker /sw.js, /app-version for the update prompt, /app-installed for iPhone.",
                "Assistant: services/assistant.py engine, services/assistant_learn.py learning layer, services/assistant_warmup.py (25 s after start, then every 10 min).",
                "White-label: services/whitelabel.py (app_settings keys wl_*), neutral images when nothing is uploaded.",
                "Care agents: care_agent_windows (tray) and care_agent_mac (menu bar) packaging; /care/api/v1 returns warranty_message.",
                "E-mail: settings in app_settings, Microsoft 365 Graph sending, Reply-To, new layout.",
                "Startup jobs: weekly QA tracking, release fix counts, repeated-row clean-up and automated test results.",
            ]),
            ("Performance", "Measured on a copy of production data:", {
                "cols": ["Page / action", "Before", "After"],
                "rows": [
                    ["L1/L2 queue", "6.0 s", "~1.5 s"],
                    ["Parts GRN", "12 s", "~1.5 s"],
                    ["Daily Stock workbook", "~100 s", "~5 s"],
                    ["Bulk move of 3,500 tags to Ready", "87 s", "10 s"],
                    ["Bulk sale of 6,374 tags", "~80 s", "~19 s"],
                    ["All Inventories export", "—", "5× faster, .xlsx with ageing"],
                ],
            }),
        ],
    },
    # ───────────────────────────────────────────────────────────── 06
    "06": {
        "title": "UAT & Disaster Recovery",
        "sections": [
            ("UAT", None, [
                "Product Management › UAT Analysis adds one business-check scenario per week (Pending Execution until a person records the result), linked to that week's requirement.",
                "Weekly requirements, test cases and defects are created on every deploy from the commit history and the test index; repeats from the old numbering are removed and release titles now count fixes.",
                "TEST_RUN_LINE",
            ]),
            ("Disaster recovery", None, [
                "Nightly database backups are encrypted (AES-256) and can be copied off the server with rclone (OXYPC_BACKUP_REMOTE); the admin Backup page lists them.",
                "Monthly restore check: deploy/oxypc-restore-test.sh restores the newest backup into a throwaway database, counts key tables and drops it — the live database is never touched.",
                "Partner payment proofs (private_uploads/) are kept on the server across rebuilds (bind mount).",
                "Staging (app.oxypc.org, main branch) never sends e-mail and shows “Staging Only - Not a Main Server”; production deploys from the staging branch.",
                "Uptime check (GitHub Actions) watches production; staging is reachable only on the office network.",
                "Incident and access runbook updated with contacts, the server access list and a sign-off line (5 Dec).",
            ]),
        ],
    },
    # ───────────────────────────────────────────────────────────── 07
    "07": {
        "title": "Design System v2.8",
        "sections": [
            ("What's new in v2.8", "Additions since v2.7 (6 Nov). The code stays the source of truth: static/css/app.css, theme-a2.css, dark.css, motion.css.", [
                "A2 theme (2 Dec): light green sidebar with section bars and active / hover triangles, dark KPI tiles, tint category tiles, flush table cards, sky-blue card headers.",
                "Dark theme (8 Dec, static/css/dark.css): black page, grey cards, readable text, badges and inputs, amber row hover.",
                "Card header titles: uppercase, weight 500, 0.875rem, no icon, on every page.",
                "Layout breakpoints: phone / tablet layout up to 1179 px, desktop from 1180 px; filters fold into one Filters sheet; dropdowns and dates open as bottom sheets on phones.",
                "One font everywhere: Inter with equal-width digits for codes and tag numbers.",
                "Short amounts on screen: above 99,999 as NN.NN Lk / Cr / Ar; documents keep full figures.",
                "Four button sizes (24 px in tables); top bar Raise Ticket filled orange; Assistant icon box gold like the sparkle.",
            ]),
            ("Tables", None, {
                "cols": ["Part", "Rule"],
                "rows": [
                    ["Header", "Title, search and count on the left; filters, Reset and Export on the right; one line, the search shrinks before anything wraps."],
                    ["Checkboxes", "Drawn by the app on every device, 18 px: slate border when tickable, navy fill with white tick when ticked, dash when part-ticked, grey when it can't be ticked (disabled / read-only); dark-theme versions."],
                    ["Row hover / select", "A 4 px accent bar grows on the first cell on hover; a ticked row keeps the bar with a 10% tint and settles after a press."],
                    ["Loading", "Grey shimmer rows until a fetching table has its rows; rows fade in."],
                    ["Stage change", "The Stage badge flips to the new stage; a row that leaves the page slides out before the table redraws."],
                    ["Models", "One Models tab with a Card | Table switch; both headers show the same title, tags count and actions."],
                ],
            }),
            ("Motion (micro-interactions)", "Shared motion.css / motion.js; every effect is switched off under prefers-reduced-motion.", [
                "Feedback: submit spinner then tick, scan / field error shake, toasts with a timer bar, copy toast on the browser's own copy, autosave “Saving… / saved”.",
                "Numbers and badges: dashboard count-up, pill count roll, badge flip on change, bell bump.",
                "Movement: sliding tab underline and Card / Table switch, smoother collapses, pop-ups, dropdowns and tooltips, sidebar slide, sheet spring, drag-list glide, sort and empty-state fades.",
                "Upload panel: file name, rows, size and a bar (“Uploading…”, “Checking N rows…”) under a CSV / Excel form's button.",
                "Spring timing: --oxy-spring (linear() curve with a cubic-bezier fallback); modals use 0.3 s like Bootstrap.",
            ]),
        ],
    },
}
