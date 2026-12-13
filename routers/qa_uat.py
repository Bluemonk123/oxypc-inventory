"""
QA / UAT Tracking Module
========================
Routes:
  GET  /qa/                        — Dashboard (metrics + KPIs)
  GET  /qa/requirements            — Requirements list + RTM link
  POST /qa/requirements/new        — Create requirement
  POST /qa/requirements/{id}/status — Update status
  GET  /qa/test-cases              — Test cases list
  POST /qa/test-cases/new          — Create test case
  POST /qa/test-cases/{id}/execute — Log execution result
  GET  /qa/defects                 — Defect tracker
  POST /qa/defects/new             — Log defect
  POST /qa/defects/{id}/status     — Update defect status
  GET  /qa/uat                     — UAT scenarios list
  POST /qa/uat/new                 — Create UAT scenario
  POST /qa/uat/{id}/execute        — Record UAT result + sign-off
  GET  /qa/releases                — Release list
  POST /qa/releases/new            — Create release
  POST /qa/releases/{id}/status    — Advance release status
  GET  /qa/rtm                     — Requirement Traceability Matrix
"""
from __future__ import annotations

import os
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from utils.timezone import app_now
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, Request, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user, require_roles, verify_csrf
from services.audit_engine import audit
from database import get_db
from models.user import User, UserRole
from models.qa_uat import (
    QARequirement, QATestCase, QATestExecution, QADefect,
    QAUATScenario, QARelease,
    RequirementSource, RequirementStatus, RequirementPriority,
    TestCaseType, TestCaseStatus, ExecutionStatus,
    DefectSeverity, DefectPriority, DefectStatus,
    UATStatus, ReleaseStatus,
)
from templates_config import templates

# CSRF on every QA write (2026-11-04): the forms already send csrf_token; GETs skip it.
from services import whitelabel as _wl   # file names / titles follow White-label Settings (2026-12-12)
router = APIRouter(prefix="/qa", tags=["qa-uat"], dependencies=[Depends(verify_csrf)])

_PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Any logged-in user can view; admin + inventory_manager + qc_inspector can edit
_UAT_PATHS = ("/qa/uat", "/qa/requirements", "/qa/test-cases", "/qa/defects")
_UX_PATHS = ("/qa/workflow", "/qa/journeys", "/qa/database-diagram", "/qa/stage-workflows")


def qa_module_for(path: str) -> str:
    """Permission Matrix row for a Product Management page (2026-11-05):
    QA Dashboard = "qa", UAT Analysis = "qa_uat", UX Journeys = "qa_ux"."""
    if path.startswith(_UAT_PATHS):
        return "qa_uat"
    if path.startswith(_UX_PATHS):
        return "qa_ux"
    return "qa"


async def _qa_access(request: Request, current_user: User = Depends(get_current_user)) -> User:
    """Product Management pages (2026-11-05, Pankaj): admin, or a role with
    Enable ticked on that page's Permission Matrix row (QA Dashboard / UAT
    Analysis / UX Journeys). Strict — a role with no row is NOT allowed (was:
    any signed-in user could open /qa/... by typing the address)."""
    from models.role_permissions import has_explicit_perm
    role = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
    if not has_explicit_perm(role, qa_module_for(request.url.path)):
        raise HTTPException(status_code=403, detail="Your role does not have access to this Product Management page.")
    return current_user


_view  = _qa_access
_edit  = require_roles(UserRole.admin, UserRole.inventory_manager, UserRole.qc_inspector)
_admin = require_roles(UserRole.admin, UserRole.inventory_manager)


# ── helpers ───────────────────────────────────────────────────────────────────

_HARDCODED_COMMITS = [
    # ── 2026-07-07 ──────────────────────────────────────────────────────────────
    {"date": "2026-07-07", "msg": "Lot Add/Edit: Quantity and Buying Price made optional (default qty=1, price=0 when left blank)", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-07", "msg": "Dealer Bulk Upload: business name duplicate check is now case-insensitive; phone field rejects multi-number/garbage entries instead of storing them silently", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-07-07", "msg": "Move Device page: removed forced-uppercase on all 3 tabs' scan fields; Tag Number lookup made case-insensitive to match", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-07-07", "msg": "Fixed Product IQC showing only 50 of 4500+ records — converted 9 pages (IQC, Sales List, Dealers List, WhatsApp Audit, Stress Test, L1/L2/L3 Repair, Lot Overview, TRC Production, Market Intel, System Audit Log) from server-side page/page_size pagination to full-fetch + client-side pagination; also found and fixed 4 tables with paging disabled entirely", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-07-07", "msg": "App-wide: standardized every DataTable to 12 rows/page with pagination centered at the bottom; removed 18 hard backend row-caps (500/1000/5000 etc.) that were silently truncating list pages across devices, GRN, transfers, dealers, telecalling, admin, reports and more", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-07", "msg": "Devices bulk upload expanded to cover every IQC entry field — full physical inspection checklist (screen/panel/keyboard/touchpad/ports) now included in the template and parser, not just core device fields; removed redundant CSV Template button from Product IQC page", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-07", "msg": "Wired Device Type filter dropdowns (Overall Inventory, Stock Inward/TRC, IQC list + bulk modal + entry form) to Master Data instead of hardcoded lists; fixed 'Purchase Orders: PO Category' missing from the Master Data configuration page", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-07-07", "msg": "Purchase Order form reworked with Item Name/Description/PO Category/Lot No line items, GSTIN + City/State/Pincode with supplier autofill; PO list gets a Generate PO download button using real Company Settings", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-07", "msg": "Part Master table: added GRN column with Harvested badge, reordered columns; Ready to Sale: Model Summary gets checkboxes, Total Count Sold, and Request/Sell actions; TRC Dashboard: new Sales Request for Lot table", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-07", "msg": "Fixed GRN→Part Master sync failing silently on part-code collisions (now upserts instead of erroring the whole GRN); added soft-delete to GRN and Part Master records", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-07-07", "msg": "Added Attendance Config (group-manager scoping), Part Master bulk upload, PO Quantity field rename, and Harvest modal cleanup (table now auto-refreshes on save instead of requiring a manual reload)", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-07", "msg": "Fixed a bulk-upload upstream/timeout error on large CSVs; Move Item multi-scan support; Attendance Check In modal with duration rules", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-07-07", "msg": "Mirrored Part GRN line items into Part Master automatically; renamed L1 Engineer role label", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-07", "msg": "Added Invoice Number/PO Number fields to the IQC Customise (bulk Apply Grade/Device Type) modal; Device Type column added across inventory pages", "category": "Enhancement", "badge": "success"},
    # ── 2026-07-06 ──────────────────────────────────────────────────────────────
    {"date": "2026-07-06", "msg": "Sourcing Sales role now sees all-user dealer/call records (previously scoped only to Telecaller); Dealer Call Log field revisions; Assigned/User columns added", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-06", "msg": "Fixed TRC Manager Approve button visibility for custom roles; Dealer Management filter/pagination/AJAX overhaul; added Dealer Quotation feature", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-07-06", "msg": "Added Parts Consumption/IQC/Dashboard feature batch; fixed a page-title caching bug", "category": "Enhancement", "badge": "success"},
    # ── 2026-07-05 ──────────────────────────────────────────────────────────────
    {"date": "2026-07-05", "msg": "Fixed a 500 error on Assign User; added pagination; shared the Add Dealer modal across pages; hardened bulk upload error handling", "category": "Bug Fix", "badge": "danger"},
    # ── 2026-07-04 ──────────────────────────────────────────────────────────────
    {"date": "2026-07-04", "msg": "Fixed admin ticket visibility bug; Attendance Report gets a Role column defaulting to today-only view", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-07-04", "msg": "Removed the inline qty field from Parts Consumption's Action column; fixed In Stock not crediting correctly after a Sourcing Request is closed post-verification", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-07-04", "msg": "Part Request lifecycle status sync; Inventory Search gets pagination + search; Lot Detail page improvements", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-04", "msg": "Device Profile Parts Consumption: added Verify button and a Changed pill for handed-over parts", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-04", "msg": "Added Sidebar Config module for renaming sidebar labels, plus Permission Matrix updates", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-04", "msg": "Renamed the Assign Social Leads route path; fixed an accordion status-filter bug; reordered Zone dropdown options", "category": "Bug Fix", "badge": "danger"},
    # ── 2026-07-03 ──────────────────────────────────────────────────────────────
    {"date": "2026-07-03", "msg": "Added production DB drift-fix migration scripts (already applied to production)", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-03", "msg": "Fixed two production 500 errors and removed an N+1 query on Storage Location Master", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-07-03", "msg": "Dealer Call Log quantities; Application Settings permission matrix; Stock Inward location cascade; Attendance Role column; Storage Location edit", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-03", "msg": "Device Edit/IQC parity; Model/Lot-based tables; optional Lot + text-box specs; Dealer Management overhaul", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-03", "msg": "Unified Part Category across all parts modals; wired CRM detail dropdowns; fixed Device Detail Location fields and Inventory Search export", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-07-03", "msg": "Added 34 new Master Data dropdown categories with a cache-backed master_options() Jinja global", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-03", "msg": "Added Not In Stock/High Price/Invalid Number statuses, a Status filter, and accordion pill counts to Assign Social Leads", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-03", "msg": "Fixed sidebar scroll position to be exact — no visible jump on nav click", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-07-03", "msg": "Added a connection watchdog — full-screen loader instead of a raw 502 page during backend downtime", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-03", "msg": "Fixed the sidebar resetting scroll to top on every navigation", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-07-03", "msg": "Renamed Category to Part Category app-wide; added Part Category cascade to the New Request/Replace modal", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-03", "msg": "Reworked Assign Social Leads: no-reload modals, deal-detail fields, summary cards", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-03", "msg": "Added telecalling deal-detail fields to the call log and dashboard, admin-managed via Master Data", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-03", "msg": "Added one-shot migration/verification scripts, uploaded manuals, and a warranty-agent Phase 2 scoping doc", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-03", "msg": "Added a 24-item UI/feature batch: session-expiry fix, IQC location cascade, Move Device 3-tab rework, Stock Inward/TRC cost tables, CRM sourcing docs, Part Master sync fix", "category": "Enhancement", "badge": "success"},
    # ── 2026-07-01 ──────────────────────────────────────────────────────────────
    {"date": "2026-07-01", "msg": "Left nav: WA Audit Log + Parts Purchased/Tracking/Consumption moved into Application Settings; Company Setting + Cost Config moved into FINANCE section", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-01", "msg": "Sidebar auto-scroll-to-bottom on page load fixed (stale scroll-position restore removed)", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-07-01", "msg": "Cache-Control: no-store added to all auth/home redirects — prevents stale-redirect browser caching after deploys", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-07-01", "msg": "Inventory Search is now the true application home page — root \"/\" redirects here; Admin Dashboard moved to its own /dashboard URL", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-01", "msg": "Diagnose Agent status UI: fixed stuck \"Agent is running\" state when the agent wasn't actually running; now a continuous self-correcting poller", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-07-01", "msg": "IQC: new interactive Keyboard & Click Test — technician presses every key and clicks left/right; Keyboard Working / Click Functional auto-fill Yes only if everything registered", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-01", "msg": "User Management column reorder: Full Name, Role, Last Login, Username, Created By, Status, Actions; Perms button removed from Actions", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-01", "msg": "Master Data: new \"Role Additional Permissions\" tab (File Upload/Download/Export, Print Page, Add New Data) with role rename + edit support", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-01", "msg": "Stress Test always showing FAIL — root cause (WiFi ping to public IP blocked by LAN firewalls) fixed; real macOS support added for USB/battery/display tests", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-07-01", "msg": "New TeleSales Dashboard page — Business Snapshot (Dealers, Device Requests, Sales, Returns) moved out of Telecalling Dashboard into its own page", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-01", "msg": "Final QC: 3 price values shown per device — Current Unit Price, After Repair Price, Updated Price; Device Detail P&L now itemizes each part consumed", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-01", "msg": "Renamed \"Assign Leads\" to \"Assign Social Leads\" across nav, Permission Matrix, and Landing Pages", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-01", "msg": "Role labels renamed: Cosmetic Manager → Inventory Manager, Store Manager → Parts Manager, IQC Inspector → IQC Handler, QC Manager → QC Handler; Master Data role dropdown synced with Add User page", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-01", "msg": "Dealer follow-ups: date + time on Call Log and Dealer Detail; Today Follow-ups button added; Follow-ups Due card no longer clickable; follow-up counts scoped to logged-in user unless admin", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-01", "msg": "New Assign Dealer Leads module — bulk-assign dealers to users via checkbox multi-select", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-01", "msg": "Global card styling: consistent card-header padding, card-body table padding + rounded corners app-wide", "category": "Enhancement", "badge": "success"},
    {"date": "2026-07-01", "msg": "App CSS not reflecting after edits — added cache-busting version query string to the stylesheet link", "category": "Bug Fix", "badge": "danger"},
    # ── 2026-06-30 ──────────────────────────────────────────────────────────────
    {"date": "2026-06-30", "msg": "Speed: GZip compression added (1 KB+ responses); role-based post-login redirect — non-admin users land on their first accessible nav item, not Admin Dashboard", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-30", "msg": "Nav: Inventory Locations moved to INVENTORY section below Scrap Products; QA Dashboard + Manuals added to Landing Pages admin and Permission Matrix", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-30", "msg": "GRN post IQC: scan-to-select barcode input with selected-count badge; Map this GRN always visible (Validate GRN removed)", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-30", "msg": "Role badge: unknown/custom roles prettified in global header (e.g. 'trc_manager' → 'TRC Manager')", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-30", "msg": "L1/L2/L3 Repair tables: Bucket column added showing bucket mapped to each Tag Number", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-30", "msg": "Role label in global header badge via Jinja2 global helper (e.g. 'inventory_manager' → 'Cosmetic Manager')", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-30", "msg": "Device Detail: Edit button always visible; Edit icon alongside View on Inventory Search list", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-30", "msg": "Stock Inward: Move-to-Stock section + Transfer button removed; Assign Bucket in table toolbar; 8-row pagination on both tables", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-30", "msg": "Invoice Number on Device Detail + Inventory Search; Devices Returned (In/Out of Warranty) on TRC Dashboard", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-30", "msg": "Bucket/Carton system: Stock Inward grouping workflow + TRC Production bucket allocation", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-30", "msg": "Parts GRN: 500 error fix (wrong session key); Source + Added As columns; Parts Dashboard tab/column/action fixes", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-30", "msg": "IQC: form field reorganisation + Parts GRN module (record parts received from suppliers)", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-30", "msg": "Finance: CustomerReceipt missing Contact + Dealer relationships added (was causing 500 on Accounts pages)", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-30", "msg": "Sales Report: date string → datetime parse fix; date range filter UI added to report page", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-30", "msg": "IQC Diagnose Agent: HTTPS detection enabled for app.oxypc.com (was blocked by mixed-content check)", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-30", "msg": "Permission Matrix expanded; Landing Pages admin module added; nav restructured with collapsible sections", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-30", "msg": "Role renames across system; warranty status in Device Detail; Return form Check button added", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-30", "msg": "CRM Lead Call: stray relationship removed (was causing startup crash preventing all logins)", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-30", "msg": "CRM Assign Leads: new module for ad-campaign lead management with funnel stage tracking", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-30", "msg": "Global Raise Ticket system: any user can raise a support ticket; per-user Tickets Raised page", "category": "Enhancement", "badge": "success"},
    # ── 2026-06-29 ──────────────────────────────────────────────────────────────
    {"date": "2026-06-29", "msg": "HTTPS force-redirect loop fix on Railway; IQC Diagnose Agent ping suppressed on HTTPS (was causing browser mixed-content console errors)", "category": "Bug Fix", "badge": "danger"},
    # ── 2026-06-27 ──────────────────────────────────────────────────────────────
    {"date": "2026-06-27", "msg": "Mobile sidebar vertical scroll; Manuals dir safety on restricted filesystems", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-27", "msg": "PDF download 500 error — invalid Latin-1 character in Helvetica font", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-27", "msg": "Manuals module: 15 downloadable PDF learning manuals with Share-to-user notification", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-27", "msg": "Mobile navigation: hamburger opens fixed sidebar overlay with backdrop", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-27", "msg": "TRC Dashboard title + Devices Returned section (Within/Out of Warranty tables)", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-27", "msg": "QA Dashboard: Recent Changes 60-day changelog section", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-27", "msg": "User Management: email field added to profile page and user form", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-27", "msg": "Login: renamed title; clickable username in topbar opens profile page", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-27", "msg": "IQC Storage Health + Fan Sound fields editable; Stress Test 500 errors fixed", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-27", "msg": "QC table: 'Verify QC' + 'Go Cleaning' buttons renamed; Tag Number clickable", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-27", "msg": "Final QC: first device accordion open, rest collapsed; device count badge", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-27", "msg": "Escape % in DATABASE_URL when writing to configparser (config.ini fix)", "category": "Bug Fix", "badge": "danger"},
    # ── 2026-06-26 ──────────────────────────────────────────────────────────────
    {"date": "2026-06-26", "msg": "Sprint 31 — IQC overhaul, GRN AJAX, Assign Stock defaults, Parts Replace, Scrap Verify, Sale PDF import, Notifications", "category": "Sprint Release", "badge": "primary"},
    {"date": "2026-06-26", "msg": "Server-side stress testing — removes dependency on standalone OxyQC desktop app", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-26", "msg": "Stress Test page redesign — live 2/3 + 1/3 split panel layout", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-26", "msg": "Web-based installer wizard (WordPress-style first-time setup at /setup)", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-26", "msg": "Register StressTestResult in models __init__ for Alembic discovery", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-26", "msg": "Stress panel: clear default agent URL; help text for server-side setup", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-26", "msg": "IQC diagnose: touchpad logic-board detection, fan detection, battery health fill", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-26", "msg": "Sales table DataTables column count error fixed; Download invoice link fixed", "category": "Bug Fix", "badge": "danger"},
    # ── 2026-06-24 ──────────────────────────────────────────────────────────────
    {"date": "2026-06-24", "msg": "Edit Device: replicates IQC Entry layout; all IQC fields editable", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-24", "msg": "IQC: per-station OxyQC Diagnose agent + expanded hardware auto-detection", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-24", "msg": "IQC: Download Agent button + agent button states (blue/grey/green)", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-24", "msg": "IQC: Battery health fallbacks added to PowerShell diagnose probe", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-24", "msg": "IQC: Display + Keyboard & Touchpad panel-style cards; one-row grade/floor/warehouse", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-24", "msg": "IQC: Screen-functional/defect detection + Charging Port field added", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-24", "msg": "Dispatch (TRC): Grade D removed; A|B side-by-side + C full-width; 6-row pagination", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-24", "msg": "Final QC: 3-column card — IQC details, repair history + parts, decision form", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-24", "msg": "Nav: optional accordion + TRC telecaller filter row + sticky Stage Timeline", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-24", "msg": "Nav: renamed labels + moved TRC Dashboard; Parts Consumption for all roles", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-24", "msg": "Parts tabs: export + checkboxes; column hides; stage layout improvements", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-24", "msg": "IQC screen size detection + HDD field rename and reorder", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-24", "msg": "IQC battery-health cap; touchpad missing/click + speaker Not-Checked fixed", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-24", "msg": "Control engine: same-stage no-op transitions allowed (fixes Start Repair 403)", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-24", "msg": "Permissions: custom roles pass non-admin route gates (fixes 403 on enabled modules)", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-24", "msg": "Permissions: Enable is master switch; 'Not Working' option removed", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-24", "msg": "Transfers: never insert NULL warehouse; Cosmetic Skip to Final QC shortcut", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-24", "msg": "DataTables column count warning fixed on Parts Dashboard", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-24", "msg": "IQC: OxyQC_Agent.exe shipped in repo so Diagnose download works on production", "category": "Bug Fix", "badge": "danger"},
    # ── 2026-06-23 ──────────────────────────────────────────────────────────────
    {"date": "2026-06-23", "msg": "Sprint 30 — warranty/returns/GRN-post-IQC + per-user WhatsApp + global error modal", "category": "Sprint Release", "badge": "primary"},
    {"date": "2026-06-23", "msg": "GRN: map records to Stock Inward; tables 5/page recent-first; admin nav accordions", "category": "Enhancement", "badge": "success"},
    {"date": "2026-06-23", "msg": "GRN: soft-delete on both GRN pages + clearer duplicate messages", "category": "Enhancement", "badge": "success"},
    # ── 2026-06-22 ──────────────────────────────────────────────────────────────
    {"date": "2026-06-22", "msg": "Sprint 31 — TRC Production, Scrap Products, WorkID Status, GRN validate, repair routing, OxyQC USB import", "category": "Sprint Release", "badge": "primary"},
    {"date": "2026-06-22", "msg": "Database migration fixed for empty database", "category": "Bug Fix", "badge": "danger"},
    {"date": "2026-06-22", "msg": "Database password setup fixed", "category": "Bug Fix", "badge": "danger"},
    # ── 2026-06-13 ──────────────────────────────────────────────────────────────
    {"date": "2026-06-13", "msg": "Sprint 29 — work-order/parts/dispatch workflow + 21 feature enhancements", "category": "Sprint Release", "badge": "primary"},
]


# Conventional-commit prefix -> (category, badge). Checked in order; first match wins.
_COMMIT_PREFIX_MAP = [
    ("fix:",     ("Bug Fix", "danger")),
    ("feat:",    ("Enhancement", "success")),
    ("style:",   ("Enhancement", "success")),
    ("refactor:",("Enhancement", "success")),
    ("rename:",  ("Enhancement", "success")),
    ("perf:",    ("Enhancement", "success")),
    ("docs:",    ("Enhancement", "success")),
    ("chore:",   ("Enhancement", "success")),
    ("ci:",      ("Enhancement", "success")),
    ("test:",    ("Enhancement", "success")),
]


def _changelog_file_lines(after_date: str) -> list[str]:
    """qa_docs/changelog.txt lines ("sha|YYYY-MM-DD|subject", newest first)
    dated on or after `after_date`."""
    import os
    path = os.path.join(_PROJECT_ROOT, "qa_docs", "changelog.txt")
    try:
        with open(path, encoding="utf-8") as fh:
            out = []
            for ln in fh:
                parts = ln.rstrip("\n").split("|", 2)
                if len(parts) == 3 and parts[1] >= after_date:
                    out.append(ln.rstrip("\n"))
            return out
    except OSError:
        return []


def _auto_commits_since(after_date: str) -> list[dict]:
    """Pull every real git commit strictly after `after_date` (YYYY-MM-DD) and
    turn each into a changelog entry, inferring category/badge from the
    conventional-commit prefix. This is what makes new commits show up on the
    QA Dashboard automatically — no manual list edit needed going forward.
    Best-effort: returns [] on any git/parsing failure rather than raising,
    since the changelog must never break page load."""
    try:
        lines = None
        try:
            result = subprocess.run(
                ["git", "log", f"--since={after_date} 00:00:00",
                 "--format=%H|%ad|%s", "--date=format:%Y-%m-%d", "--no-merges"],
                cwd=_PROJECT_ROOT, capture_output=True, text=True, timeout=10,
            )
            if result.returncode == 0 and result.stdout.strip():
                lines = result.stdout.strip().splitlines()
        except Exception:
            lines = None
        if lines is None:
            # Production runs in Docker without .git (2026-11-04): read the
            # changelog file committed with every push (_gen_qa_changelog.py).
            lines = _changelog_file_lines(after_date)
        entries = []
        seen_subjects = set()
        for line in lines:
            parts = line.split("|", 2)
            if len(parts) != 3:
                continue
            _sha, date, subject = parts
            subject = subject.strip()
            if not subject or subject in seen_subjects:
                continue
            seen_subjects.add(subject)
            # Skip the automated exe-rebuild noise commit — not a product change.
            if "[skip ci]" in subject:
                continue
            category, badge = "Enhancement", "success"
            msg = subject
            for prefix, (cat, bg) in _COMMIT_PREFIX_MAP:
                if subject.lower().startswith(prefix):
                    category, badge = cat, bg
                    msg = subject[len(prefix):].strip()
                    break
            entries.append({"date": date, "msg": msg, "category": category, "badge": badge})
        return entries
    except Exception:
        return []


def _get_recent_commits() -> list[dict]:
    """Changelog for the QA dashboard: curated hand-written entries (more
    descriptive than raw commit subjects) for everything up to the latest
    hardcoded date, PLUS every real git commit after that date pulled
    automatically — so new work shows up here without editing this file.
    Full history, not windowed to any number of days — the Global Table
    module on the template side paginates it instead of a server-side cap.
    """
    latest_hardcoded_date = max((c["date"] for c in _HARDCODED_COMMITS), default="1970-01-01")
    # Start the automatic pull the day AFTER the last curated date, so today's
    # already-hand-written entries above never get duplicated by the auto-pull.
    cutoff = (datetime.strptime(latest_hardcoded_date, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    auto_entries = _auto_commits_since(cutoff)
    # Newest first, same as the hardcoded list's ordering.
    auto_entries.sort(key=lambda e: e["date"], reverse=True)
    return auto_entries + _HARDCODED_COMMITS


def _week_start(date_str: str):
    d = datetime.strptime(date_str, "%Y-%m-%d").date()
    return d - timedelta(days=d.weekday())


async def auto_track_releases(db: AsyncSession) -> list[str]:
    """Keep QARelease tracking current automatically, called from main.py's
    startup event — so every deploy (which is every real commit + restart in
    this project's workflow) closes out any past week of real changelog
    activity that doesn't have a release yet, the same way
    seed_qa_backfill_jul17_sep24.py did for the gap that had already
    accumulated by 2026-09-24. That script is the one-off catch-up; this is
    what stops the gap from ever reopening.

    Only CLOSED past weeks (ending before the current week) are turned into
    releases — never the in-progress current week, so a server restarted
    more than once in the same week (routine during active development)
    never creates a partial, still-growing release. The cutoff is always
    read from the latest existing release's own release_date, so this is
    naturally idempotent: once a week has a release, re-running finds
    nothing left to do for it.

    Returns the list of version strings created (empty if already current).
    """
    latest = (await db.execute(
        select(QARelease).where(QARelease.version.op("~")(r"^v\d+\.\d+\.\d+$"))
        .order_by(QARelease.release_date.desc()).limit(1)
    )).scalars().first()
    if not latest or not latest.release_date:
        return []  # no baseline to work from — nothing to safely auto-track yet

    cutoff = latest.release_date.strftime("%Y-%m-%d")
    major, minor, _patch = latest.version.lstrip("v").split(".")
    next_minor = int(minor) + 1

    commits = _get_recent_commits()
    since = [c for c in commits if c["date"] > cutoff]
    if not since:
        return []
    since.sort(key=lambda c: c["date"])

    this_week_start = _week_start(app_now().strftime("%Y-%m-%d"))
    groups: dict = {}
    for c in since:
        ws = _week_start(c["date"])
        if ws >= this_week_start:
            continue  # in-progress week — leave for next time it's actually closed
        groups.setdefault(ws, []).append(c)

    now = app_now()
    created = []
    for week_start in sorted(groups):
        items = groups[week_start]
        dates = sorted({i["date"] for i in items})
        start_d, end_d = dates[0], dates[-1]
        from services.qa_weekly import is_fix   # same rule as the weekly Defects (2026-12-13)
        bug_fixes = [i["msg"] for i in items if i["category"] == "Bug Fix" or is_fix(i["msg"])]
        others = [i["msg"] for i in items if not (i["category"] == "Bug Fix" or is_fix(i["msg"]))]

        version = f"v{major}.{next_minor}.0"
        start_label = datetime.strptime(start_d, "%Y-%m-%d").strftime("%b %d")
        end_label = datetime.strptime(end_d, "%Y-%m-%d").strftime("%b %d")
        title = f"{start_label}-{end_label} batch — {len(items)} changes ({len(bug_fixes)} fixes)"

        desc_parts = others + ([f"Fixes: {'; '.join(bug_fixes)}"] if bug_fixes else [])
        description = " + ".join(desc_parts)
        if len(description) > 1800:
            description = description[:1800].rsplit(" + ", 1)[0] + " + …"

        release_dt = datetime.combine(datetime.strptime(end_d, "%Y-%m-%d").date(), datetime.min.time().replace(hour=18))
        planned_dt = datetime.combine(datetime.strptime(start_d, "%Y-%m-%d").date(), datetime.min.time().replace(hour=9))

        db.add(QARelease(
            version=version, title=title, description=description,
            status=ReleaseStatus.deployed,
            planned_date=planned_dt, release_date=release_dt,
            qa_sign_off_by="system-auto", qa_sign_off_at=release_dt,
            # created_at = release_dt, not `now` — Recent Releases / the
            # Releases list both order by created_at.desc(); every row
            # sharing `now` would sort in insertion order instead of
            # newest-release-first (same bug the backfill script hit first).
            created_by="system-auto", created_at=release_dt, updated_at=now,
        ))
        created.append(version)
        next_minor += 1

    if created:
        await db.commit()
    return created


def _s(v: Optional[str]) -> Optional[str]:
    """Return None for blank strings."""
    return v.strip() or None if v else None


def _dt(v: Optional[str]) -> Optional[datetime]:
    """Parse YYYY-MM-DD[THH:MM] into datetime, or return None."""
    if not v or not v.strip():
        return None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(v.strip(), fmt)
        except ValueError:
            continue
    return None


# ── Dashboard ─────────────────────────────────────────────────────────────────

@router.get("/", response_class=HTMLResponse)
async def qa_dashboard(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_view),
):
    # Quick counts for KPI cards
    async def _count(model, *filters):
        q = select(func.count()).select_from(model)
        for f in filters:
            q = q.where(f)
        return (await db.execute(q)).scalar() or 0

    # Requirements
    total_reqs   = await _count(QARequirement)
    open_reqs    = await _count(QARequirement, QARequirement.status == RequirementStatus.open)

    # Test cases
    total_tcs    = await _count(QATestCase, QATestCase.status == TestCaseStatus.active)
    automated    = await _count(QATestCase, QATestCase.is_automated == True,
                                QATestCase.status == TestCaseStatus.active)

    # Executions: the latest result of each test case (2026-12-13 — was all-time
    # totals, which would count every automated run again on every deploy).
    _latest: dict = {}
    for _tc_id, _st in (await db.execute(
            select(QATestExecution.test_case_id, QATestExecution.status)
            .order_by(QATestExecution.executed_at.desc()))).all():
        _latest.setdefault(_tc_id, _st)
    exec_pass    = sum(1 for v in _latest.values() if v == ExecutionStatus.pass_)
    exec_fail    = sum(1 for v in _latest.values() if v == ExecutionStatus.fail)
    exec_total   = exec_pass + exec_fail
    from services.qa_weekly import test_run_summary
    test_run     = test_run_summary()

    # Defects by status
    def_new      = await _count(QADefect, QADefect.status == DefectStatus.new)
    def_open     = await _count(QADefect, QADefect.status.in_([
                       DefectStatus.new, DefectStatus.assigned,
                       DefectStatus.in_progress, DefectStatus.reopened]))
    def_critical = await _count(QADefect,
                                QADefect.severity == DefectSeverity.critical,
                                QADefect.status.notin_([DefectStatus.closed, DefectStatus.wont_fix]))
    def_total    = await _count(QADefect)

    # UAT — all 4 reachable statuses counted (2026-09-24: fail/blocked were
    # silently invisible on the dashboard before; the progress bar's own
    # "% complete" was uat_pass/uat_total, conflating pass rate with
    # execution completion — a failed or blocked scenario still counts as
    # "executed", just not "passed"). 'Draft' isn't counted: it's a status
    # value in the enum but nothing in this app ever creates or sets it
    # (new scenarios default to 'Pending Execution', and the Record Result
    # modal explicitly excludes 'Draft' from its options) — unreachable.
    uat_total    = await _count(QAUATScenario)
    uat_pass     = await _count(QAUATScenario, QAUATScenario.status == UATStatus.pass_)
    uat_fail     = await _count(QAUATScenario, QAUATScenario.status == UATStatus.fail)
    uat_blocked  = await _count(QAUATScenario, QAUATScenario.status == UATStatus.blocked)
    uat_pending  = await _count(QAUATScenario, QAUATScenario.status == UATStatus.pending)
    uat_executed = uat_pass + uat_fail + uat_blocked
    uat_pct_executed = round(uat_executed / uat_total * 100) if uat_total else 0

    # Releases: most recent 5 regardless of status (2026-09-24) — every
    # release eventually reaches 'Deployed', so filtering to only non-
    # deployed/rolled-back ones left this card permanently empty ("No
    # active releases") the moment a project's releases all ship. Recent
    # releases with their real status badges is useful indefinitely; an
    # always-empty card isn't.
    recent_rel_res = await db.execute(
        select(QARelease)
        .order_by(QARelease.created_at.desc())
    )  # all releases (2026-11-04): the card scrolls to fill the SRS card's height
    recent_releases = recent_rel_res.scalars().all()

    # Recent defects (critical/high, open)
    recent_def_res = await db.execute(
        select(QADefect)
        .where(QADefect.status.notin_([DefectStatus.closed, DefectStatus.wont_fix]))
        .where(QADefect.severity.in_([DefectSeverity.critical, DefectSeverity.high]))
        .order_by(QADefect.reported_at.desc())
        .limit(8)
    )
    critical_defects = recent_def_res.scalars().all()

    recent_commits = _get_recent_commits()
    # Historical Pass/Fail proxy from real change history (2026-09-24): with
    # zero QATestExecution rows to draw on, "Bug Fix" changelog entries are
    # the only real, grounded signal of something having gone wrong — a
    # defensible stand-in for "fail" until actual test executions exist.
    # Everything else (Enhancement, Sprint Release, ...) counts as "pass".
    changelog_total = len(recent_commits)
    changelog_fail = sum(1 for c in recent_commits if c["category"] == "Bug Fix")
    changelog_pass = changelog_total - changelog_fail
    changelog_pass_rate = round(changelog_pass / changelog_total * 100, 1) if changelog_total else 0

    # Pass Rate tile: real QATestExecution data when any exists; otherwise
    # the changelog-derived proxy above instead of an unfounded 0% or a
    # blind 100% — grounded in the same 549 real records shown just below,
    # not a made-up number either way.
    if exec_total:
        pass_rate = round(exec_pass / exec_total * 100, 1)
    else:
        pass_rate = changelog_pass_rate

    return templates.TemplateResponse("qa/dashboard.html", {
        "request": request, "current_user": current_user,
        "total_reqs": total_reqs, "open_reqs": open_reqs,
        "total_tcs": total_tcs, "automated": automated,
        "exec_pass": exec_pass, "exec_fail": exec_fail,
        "exec_total": exec_total, "pass_rate": pass_rate, "test_run": test_run,
        "def_new": def_new, "def_open": def_open,
        "def_critical": def_critical, "def_total": def_total,
        "uat_total": uat_total, "uat_pass": uat_pass, "uat_pending": uat_pending,
        "uat_fail": uat_fail, "uat_blocked": uat_blocked,
        "uat_executed": uat_executed, "uat_pct_executed": uat_pct_executed,
        "recent_releases": recent_releases,
        "srs_handbook": SRS_HANDBOOK,
        "critical_defects": critical_defects,
        "recent_commits": recent_commits,
        "changelog_total": changelog_total, "changelog_pass": changelog_pass,
        "changelog_fail": changelog_fail, "changelog_pass_rate": changelog_pass_rate,
    })


# ── Requirements ──────────────────────────────────────────────────────────────

@router.get("/requirements", response_class=HTMLResponse)
async def req_list(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_view),
    status: str = "", module: str = "", priority: str = "",
):
    q = select(QARequirement).order_by(QARequirement.created_at.desc())
    if status:
        q = q.where(QARequirement.status == status)
    if module:
        q = q.where(QARequirement.module.ilike(f"%{module}%"))
    if priority:
        q = q.where(QARequirement.priority == priority)
    res = await db.execute(q)
    reqs = res.scalars().all()
    tc_counts = {str(rid): n for rid, n in (await db.execute(
        select(QATestCase.requirement_id, func.count()).where(QATestCase.requirement_id.isnot(None))
        .group_by(QATestCase.requirement_id))).all()}
    return templates.TemplateResponse("qa/requirements.html", {
        "request": request, "current_user": current_user,
        "reqs": reqs, "tc_counts": tc_counts,
        "statuses": list(RequirementStatus),
        "priorities": list(RequirementPriority),
        "sources": list(RequirementSource),
        "f_status": status, "f_module": module, "f_priority": priority,
    })


@router.post("/requirements/new")
async def req_create(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_edit),
    title: str = Form(...),
    description: str = Form(""),
    source: str = Form(RequirementSource.prd),
    priority: str = Form(RequirementPriority.medium),
    module: str = Form(""),
    req_code: str = Form(""),
):
    r = QARequirement(
        req_code=_s(req_code),
        title=title.strip(),
        description=_s(description),
        source=source,
        priority=priority,
        module=_s(module),
        created_by=current_user.full_name or current_user.username,
    )
    db.add(r)
    await db.commit()
    return RedirectResponse(f"/qa/requirements?success=Requirement+added", status_code=303)


@router.post("/requirements/{req_id}/status")
async def req_status(
    req_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_edit),
    status: str = Form(...),
):
    res = await db.execute(select(QARequirement).where(QARequirement.id == req_id))
    r = res.scalar_one_or_none()
    if not r:
        raise HTTPException(404)
    r.status = status
    await db.commit()
    return RedirectResponse("/qa/requirements?success=Status+updated", status_code=303)


# ── Test Cases ────────────────────────────────────────────────────────────────

@router.get("/test-cases", response_class=HTMLResponse)
async def tc_list(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_view),
    module: str = "", type_: str = "", status: str = "",
):
    q = select(QATestCase).order_by(QATestCase.created_at.desc())
    if module:
        q = q.where(QATestCase.module.ilike(f"%{module}%"))
    if type_:
        q = q.where(QATestCase.type == type_)
    if status:
        q = q.where(QATestCase.status == status)
    res = await db.execute(q)
    tcs = res.scalars().all()

    # Get last execution per test case (latest pass/fail)
    last_exec: dict[str, QATestExecution] = {}
    if tcs:
        tc_ids = [tc.id for tc in tcs]
        ex_res = await db.execute(
            select(QATestExecution)
            .where(QATestExecution.test_case_id.in_(tc_ids))
            .order_by(QATestExecution.executed_at.desc())
        )
        for ex in ex_res.scalars().all():
            k = str(ex.test_case_id)
            if k not in last_exec:
                last_exec[k] = ex

    # requirements for dropdown
    req_res = await db.execute(select(QARequirement).order_by(QARequirement.req_code))
    reqs = req_res.scalars().all()

    return templates.TemplateResponse("qa/test_cases.html", {
        "request": request, "current_user": current_user,
        "tcs": tcs, "last_exec": last_exec, "reqs": reqs,
        "tc_types": list(TestCaseType),
        "tc_statuses": list(TestCaseStatus),
        "exec_statuses": list(ExecutionStatus),
        "f_module": module, "f_type": type_, "f_status": status,
    })


@router.post("/test-cases/new")
async def tc_create(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_edit),
    tc_code: str = Form(""),
    requirement_id: str = Form(""),
    title: str = Form(...),
    scenario: str = Form(""),
    preconditions: str = Form(""),
    steps: str = Form(""),
    expected_result: str = Form(""),
    type_: str = Form(TestCaseType.functional),
    module: str = Form(""),
    is_automated: bool = Form(False),
):
    tc = QATestCase(
        tc_code=_s(tc_code),
        requirement_id=_s(requirement_id) or None,
        title=title.strip(),
        scenario=_s(scenario),
        preconditions=_s(preconditions),
        steps=_s(steps),
        expected_result=_s(expected_result),
        type=type_,
        module=_s(module),
        is_automated=is_automated,
        created_by=current_user.full_name or current_user.username,
    )
    db.add(tc)
    await db.commit()
    return RedirectResponse("/qa/test-cases?success=Test+case+created", status_code=303)


@router.post("/test-cases/{tc_id}/execute")
async def tc_execute(
    tc_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_edit),
    status: str = Form(...),
    actual_result: str = Form(""),
    notes: str = Form(""),
    build_version: str = Form(""),
    environment: str = Form("QA"),
):
    res = await db.execute(select(QATestCase).where(QATestCase.id == tc_id))
    tc = res.scalar_one_or_none()
    if not tc:
        raise HTTPException(404)

    ex = QATestExecution(
        test_case_id=tc.id,
        status=status,
        actual_result=_s(actual_result),
        notes=_s(notes),
        build_version=_s(build_version),
        environment=environment,
        executed_by=current_user.full_name or current_user.username,
    )
    db.add(ex)
    await db.commit()
    return RedirectResponse(
        f"/qa/test-cases?success=Execution+logged+({status})", status_code=303
    )


# ── Defects ───────────────────────────────────────────────────────────────────

@router.get("/defects", response_class=HTMLResponse)
async def defect_list(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_view),
    severity: str = "", status: str = "", module: str = "",
):
    q = select(QADefect).order_by(QADefect.reported_at.desc())
    if severity:
        q = q.where(QADefect.severity == severity)
    if status:
        q = q.where(QADefect.status == status)
    if module:
        q = q.where(QADefect.module.ilike(f"%{module}%"))
    res = await db.execute(q)
    defects = res.scalars().all()

    # test cases for dropdown
    tc_res = await db.execute(
        select(QATestCase)
        .where(QATestCase.status == TestCaseStatus.active)
        .order_by(QATestCase.tc_code)
    )
    tcs = tc_res.scalars().all()

    return templates.TemplateResponse("qa/defects.html", {
        "request": request, "current_user": current_user,
        "defects": defects, "tcs": tcs,
        "severities": list(DefectSeverity),
        "priorities": list(DefectPriority),
        "def_statuses": list(DefectStatus),
        "f_severity": severity, "f_status": status, "f_module": module,
    })


@router.post("/defects/new")
async def defect_create(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_edit),
    defect_code: str = Form(""),
    test_case_id: str = Form(""),
    title: str = Form(...),
    description: str = Form(""),
    steps_to_reproduce: str = Form(""),
    expected_result: str = Form(""),
    actual_result: str = Form(""),
    severity: str = Form(DefectSeverity.medium),
    priority: str = Form(DefectPriority.p3),
    module: str = Form(""),
    environment: str = Form("QA"),
    build_version: str = Form(""),
    assigned_to: str = Form(""),
):
    d = QADefect(
        defect_code=_s(defect_code),
        test_case_id=_s(test_case_id) or None,
        title=title.strip(),
        description=_s(description),
        steps_to_reproduce=_s(steps_to_reproduce),
        expected_result=_s(expected_result),
        actual_result=_s(actual_result),
        severity=severity,
        priority=priority,
        module=_s(module),
        environment=environment,
        build_version=_s(build_version),
        assigned_to=_s(assigned_to),
        reported_by=current_user.full_name or current_user.username,
    )
    db.add(d)
    await db.commit()
    return RedirectResponse("/qa/defects?success=Defect+logged", status_code=303)


@router.post("/defects/{defect_id}/status")
async def defect_status(
    defect_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_edit),
    status: str = Form(...),
    root_cause: str = Form(""),
    resolution: str = Form(""),
):
    res = await db.execute(select(QADefect).where(QADefect.id == defect_id))
    d = res.scalar_one_or_none()
    if not d:
        raise HTTPException(404)
    d.status = status
    if _s(root_cause):
        d.root_cause = root_cause
    if _s(resolution):
        d.resolution = resolution
    if status in (DefectStatus.fixed, "Fixed"):
        d.resolved_at = app_now()
    if status in (DefectStatus.closed, "Closed"):
        d.closed_at = app_now()
    await db.commit()
    return RedirectResponse("/qa/defects?success=Defect+updated", status_code=303)


# ── UAT Scenarios ─────────────────────────────────────────────────────────────

@router.get("/uat", response_class=HTMLResponse)
async def uat_list(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_view),
    status: str = "",
):
    q = select(QAUATScenario).order_by(QAUATScenario.created_at.desc())
    if status:
        q = q.where(QAUATScenario.status == status)
    res = await db.execute(q)
    scenarios = res.scalars().all()

    req_res = await db.execute(select(QARequirement).order_by(QARequirement.req_code))
    reqs = req_res.scalars().all()

    return templates.TemplateResponse("qa/uat.html", {
        "request": request, "current_user": current_user,
        "scenarios": scenarios, "reqs": reqs,
        "uat_statuses": list(UATStatus),
        "f_status": status,
    })


@router.post("/uat/new")
async def uat_create(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_edit),
    uat_code: str = Form(""),
    requirement_id: str = Form(""),
    title: str = Form(...),
    scenario: str = Form(""),
    acceptance_criteria: str = Form(""),
    business_owner: str = Form(""),
):
    s = QAUATScenario(
        uat_code=_s(uat_code),
        requirement_id=_s(requirement_id) or None,
        title=title.strip(),
        scenario=_s(scenario),
        acceptance_criteria=_s(acceptance_criteria),
        business_owner=_s(business_owner),
        created_by=current_user.full_name or current_user.username,
    )
    db.add(s)
    await db.commit()
    return RedirectResponse("/qa/uat?success=UAT+scenario+created", status_code=303)


@router.post("/uat/{uat_id}/execute")
async def uat_execute(
    uat_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_edit),
    status: str = Form(...),
    result_notes: str = Form(""),
    feedback: str = Form(""),
    sign_off: bool = Form(False),
):
    res = await db.execute(select(QAUATScenario).where(QAUATScenario.id == uat_id))
    s = res.scalar_one_or_none()
    if not s:
        raise HTTPException(404)
    s.status = status
    s.result_notes = _s(result_notes)
    s.feedback = _s(feedback)
    s.executed_by = current_user.full_name or current_user.username
    s.executed_at = app_now()
    if sign_off:
        s.sign_off_by = current_user.full_name or current_user.username
        s.sign_off_at = app_now()
    await db.commit()
    return RedirectResponse("/qa/uat?success=UAT+result+recorded", status_code=303)


# ── Releases ──────────────────────────────────────────────────────────────────

@router.get("/releases", response_class=HTMLResponse)
async def release_list(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_view),
):
    res = await db.execute(
        select(QARelease).order_by(QARelease.created_at.desc())
    )
    releases = res.scalars().all()
    return templates.TemplateResponse("qa/releases.html", {
        "request": request, "current_user": current_user,
        "releases": releases,
        "rel_statuses": list(ReleaseStatus),
    })


@router.post("/releases/new")
async def release_create(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_admin),
    version: str = Form(...),
    title: str = Form(""),
    description: str = Form(""),
    planned_date: str = Form(""),
    rollback_plan: str = Form(""),
    notes: str = Form(""),
):
    r = QARelease(
        version=version.strip(),
        title=_s(title),
        description=_s(description),
        planned_date=_dt(planned_date),
        rollback_plan=_s(rollback_plan),
        notes=_s(notes),
        created_by=current_user.full_name or current_user.username,
    )
    db.add(r)
    await db.commit()
    return RedirectResponse("/qa/releases?success=Release+created", status_code=303)


@router.post("/releases/{rel_id}/status")
async def release_status(
    rel_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_admin),
    status: str = Form(...),
    notes: str = Form(""),
):
    res = await db.execute(select(QARelease).where(QARelease.id == rel_id))
    r = res.scalar_one_or_none()
    if not r:
        raise HTTPException(404)
    r.status = status
    now = app_now()
    actor = current_user.full_name or current_user.username
    if status == ReleaseStatus.qa_done:
        r.qa_sign_off_by = actor
        r.qa_sign_off_at = now
    elif status == ReleaseStatus.uat_done:
        r.uat_sign_off_by = actor
        r.uat_sign_off_at = now
    elif status == ReleaseStatus.deployed:
        r.deployed_by = actor
        r.release_date = now
    if _s(notes):
        r.notes = (r.notes or "") + f"\n[{now.strftime('%d-%m-%Y %H:%M')}] {notes}"
    await db.commit()
    return RedirectResponse("/qa/releases?success=Release+status+updated", status_code=303)


# ── RTM ───────────────────────────────────────────────────────────────────────

@router.get("/rtm", response_class=HTMLResponse)
async def rtm_view(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_view),
):
    req_res = await db.execute(
        select(QARequirement).order_by(QARequirement.req_code, QARequirement.created_at)
    )
    reqs = req_res.scalars().all()

    # For each requirement load test cases with their latest execution
    rtm_rows = []
    for req in reqs:
        tc_res = await db.execute(
            select(QATestCase)
            .where(QATestCase.requirement_id == req.id)
            .where(QATestCase.status == TestCaseStatus.active)
        )
        tcs = tc_res.scalars().all()

        # Last execution per test case
        last_exec: dict[str, QATestExecution] = {}
        if tcs:
            ex_res = await db.execute(
                select(QATestExecution)
                .where(QATestExecution.test_case_id.in_([t.id for t in tcs]))
                .order_by(QATestExecution.executed_at.desc())
            )
            for ex in ex_res.scalars().all():
                k = str(ex.test_case_id)
                if k not in last_exec:
                    last_exec[k] = ex

        # UAT scenarios for this requirement
        uat_res = await db.execute(
            select(QAUATScenario)
            .where(QAUATScenario.requirement_id == req.id)
        )
        uats = uat_res.scalars().all()

        rtm_rows.append({
            "req": req,
            "test_cases": tcs,
            "last_exec": last_exec,
            "uat_scenarios": uats,
        })

    # Uncovered requirements (no test cases at all)
    uncovered = [r for r in rtm_rows if not r["test_cases"]]

    return templates.TemplateResponse("qa/rtm.html", {
        "request": request, "current_user": current_user,
        "rtm_rows": rtm_rows,
        "uncovered": uncovered,
        "total_reqs": len(reqs),
        "covered_reqs": len([r for r in rtm_rows if r["test_cases"]]),
    })


@router.get("/workflow", response_class=HTMLResponse)
async def workflow_view(
    request: Request,
    tab: str = "stage",
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_view),
):
    """Application Workflow — tabs New GRN, Re-GRN and Stage Flows (2026-11-04;
    Stage Flows moved in from the old Stage Workflows tab). Each tab: flow
    diagram (built-in, or one uploaded from Figma), PDF downloads, step journey."""
    return templates.TemplateResponse("qa/workflow.html", {
        "request": request, "current_user": current_user,
        "flows": _wl.deep(WORKFLOW_FLOWS), "workflows": _wl.deep(STAGE_WORKFLOWS),   # names follow White-label Settings
        "active_tab": tab if tab in _FLOW_TAB_KEYS else "stage",
        "uploads": {k: await _flow_upload(db, k) for k in _FLOW_TAB_KEYS},
    })


def _journeys_page(request, current_user, view, module):
    """User Journeys / Database Diagram (2026-11-05, split from the one
    Journey Diagrams tab): the combined view on top, one module at a time
    below. Data: services/qa_journeys.py; diagrams: static/qa/journeys/*.svg."""
    from services.qa_journeys import MODULES, COMBINED_PHASES, combined_columns
    keys = [m["key"] for m in MODULES]
    return templates.TemplateResponse("qa/journeys.html", {
        "request": request, "current_user": current_user, "view": view,
        "active_module": module if module in keys else keys[0],
        "modules": _wl.deep(MODULES), "phases": _wl.deep(COMBINED_PHASES), "columns": _wl.deep(combined_columns()),
    })


@router.get("/journeys", response_class=HTMLResponse)
async def journeys_view(request: Request, module: str = "", current_user: User = Depends(_view)):
    """QA › User Journeys: the end-to-end journey, then each module's."""
    return _journeys_page(request, current_user, "journeys", module)


@router.get("/database-diagram", response_class=HTMLResponse)
async def database_diagram_view(request: Request, module: str = "", current_user: User = Depends(_view)):
    """QA › Database Diagram: the combined diagram, then each module's."""
    return _journeys_page(request, current_user, "diagrams", module)


# ── Workflow downloads + uploaded diagrams (2026-11-04) ───────────────────────
_FLOW_TAB_KEYS = ("stage", "new_grn", "regrn", "parts", "supplier_deal", "customer_deal")   # tab order (2026-11-09; deals 2026-11-11)
_FLOWS_BY_KEY = {}            # filled after WORKFLOW_FLOWS is defined (below)
_FLOW_UPLOAD_DIR = os.path.join("uploads", "qa_flows")
_FLOW_UPLOAD_MAX = 10 * 1024 * 1024
_FLOW_UPLOAD_TYPES = {"png": "image/png", "jpg": "image/jpeg", "svg": "image/svg+xml", "pdf": "application/pdf"}


def _flow_or_404(key):
    f = _FLOWS_BY_KEY.get(key)
    if not f:
        raise HTTPException(404, "Flow not found")
    return f


def _pdf_response(data: bytes, filename: str):
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/workflow/{flow_key}/diagram.pdf")
async def workflow_diagram_pdf(flow_key: str, current_user: User = Depends(_view)):
    from utils.workflow_pdf import diagram_pdf
    f = _flow_or_404(flow_key)
    return _pdf_response(diagram_pdf(f["title"], f.get("sub", ""), f["diagram"]),
                         f"{_wl.file_tag()}_{flow_key}_flow_diagram.pdf")


@router.get("/workflow/{flow_key}/journey.pdf")
async def workflow_journey_pdf(flow_key: str, current_user: User = Depends(_view)):
    from utils.workflow_pdf import journey_pdf, stage_flows_pdf
    if flow_key == "stage":
        return _pdf_response(stage_flows_pdf(STAGE_WORKFLOWS), f"{_wl.file_tag()}_stage_flows.pdf")
    f = _flow_or_404(flow_key)
    return _pdf_response(journey_pdf(f["title"], f.get("sub", ""), f["steps"]), f"{_wl.file_tag()}_{flow_key}_journey.pdf")


def _upload_key(k):
    return f"qa_flow_upload_{k}"


async def _flow_upload(db, key):
    import json as _json
    from models.settings import AppSetting
    v = (await db.execute(select(AppSetting.value).where(AppSetting.key == _upload_key(key)))).scalar()
    try:
        meta = _json.loads(v) if v else None
    except ValueError:
        return None
    if meta and os.path.exists(os.path.join(_FLOW_UPLOAD_DIR, meta.get("file", ""))):
        return meta
    return None


def _sniff(head: bytes, text_head: str):
    """File type from its first bytes, never from the name."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head.startswith(b"%PDF-"):
        return "pdf"
    t = text_head.lstrip("\ufeff \t\r\n").lower()
    if (t.startswith("<?xml") or t.startswith("<svg") or t.startswith("<!--")) and "<svg" in t:
        return "svg"
    return None


_SVG_BAD = re.compile(r"<\s*script|<\s*foreignobject|\bon[a-z]+\s*=|javascript:|<\s*iframe|<\s*embed|<\s*object"
                      r"|xlink:href\s*=\s*[\"'](?!#|data:image/)|<!entity", re.I)


@router.post("/workflow/{flow_key}/upload")
async def workflow_upload(flow_key: str, request: Request, file: UploadFile = File(...),
                          db: AsyncSession = Depends(get_db), current_user: User = Depends(_view)):
    """Upload a flow diagram exported from Figma (PNG / JPG / SVG / PDF, 10 MB).
    Replaces the tab's previous upload. SVGs with scripts or event handlers are
    refused; files are served back only through workflow_uploaded (with a CSP)."""
    import json as _json
    import uuid as _uuid
    from models.settings import AppSetting
    if flow_key not in _FLOW_TAB_KEYS:
        raise HTTPException(404, "Flow not found")
    data = await file.read(_FLOW_UPLOAD_MAX + 1)
    if len(data) > _FLOW_UPLOAD_MAX:
        return JSONResponse({"ok": False, "error": "File is over 10 MB."}, status_code=400)
    ext = _sniff(data[:16], data[:2048].decode("utf-8", "ignore"))
    if ext is None:
        return JSONResponse({"ok": False, "error": "Upload a PNG, JPG, SVG or PDF exported from Figma."}, status_code=400)
    if ext == "svg" and _SVG_BAD.search(data.decode("utf-8", "ignore")):
        return JSONResponse({"ok": False, "error": "This SVG contains scripts or links and can't be shown. "
                                                   "Export it again from Figma, or use PNG / PDF."}, status_code=400)
    os.makedirs(_FLOW_UPLOAD_DIR, exist_ok=True)
    old = await _flow_upload(db, flow_key)
    fname = f"{flow_key}_{_uuid.uuid4().hex}.{ext}"
    with open(os.path.join(_FLOW_UPLOAD_DIR, fname), "wb") as fh:
        fh.write(data)
    meta = {"file": fname, "ext": ext, "name": (file.filename or fname)[:120], "size": len(data),
            "by": current_user.username, "at": app_now().strftime("%d-%m-%Y %H:%M")}
    row = (await db.execute(select(AppSetting).where(AppSetting.key == _upload_key(flow_key)))).scalar_one_or_none()
    if row is None:
        db.add(AppSetting(key=_upload_key(flow_key), value=_json.dumps(meta), description="QA Workflow uploaded diagram",
                          updated_by=current_user.username))
    else:
        row.value, row.updated_by = _json.dumps(meta), current_user.username
    await audit(db, action="QA_FLOW_DIAGRAM_UPLOADED", user=current_user, table_name="app_settings",
                record_id=_upload_key(flow_key), old_value=old, new_value=meta, request=request)
    await db.commit()
    return JSONResponse({"ok": True, "upload": meta})


@router.post("/workflow/{flow_key}/upload/remove")
async def workflow_upload_remove(flow_key: str, request: Request, db: AsyncSession = Depends(get_db),
                                 current_user: User = Depends(_view)):
    """Stop showing the uploaded diagram (the built-in one shows again). The file
    stays on disk; the audit row records which one it was."""
    from models.settings import AppSetting
    row = (await db.execute(select(AppSetting).where(AppSetting.key == _upload_key(flow_key)))).scalar_one_or_none()
    if row is None:
        return JSONResponse({"ok": True})
    old = row.value
    row.value, row.updated_by = "", current_user.username
    await audit(db, action="QA_FLOW_DIAGRAM_REMOVED", user=current_user, table_name="app_settings",
                record_id=_upload_key(flow_key), old_value={"upload": old}, request=request)
    await db.commit()
    return JSONResponse({"ok": True})


@router.get("/workflow/{flow_key}/uploaded")
async def workflow_uploaded(flow_key: str, db: AsyncSession = Depends(get_db), current_user: User = Depends(_view)):
    meta = await _flow_upload(db, flow_key)
    if not meta:
        raise HTTPException(404, "No uploaded diagram")
    path = os.path.join(_FLOW_UPLOAD_DIR, meta["file"])
    return FileResponse(path, media_type=_FLOW_UPLOAD_TYPES[meta["ext"]], headers={
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:",
        "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
        "Content-Disposition": f'inline; filename="{meta["file"]}"'})


# Workflow tab (2026-11-04): New GRN and Re-GRN as they work today. Each step:
# (title, where in the app, what happens, branches [(label, outcome, tone)]).
WORKFLOW_FLOWS = [
    {
        "key": "new_grn",
        "title": "Flow 1 — New GRN",
        "sub": "GRN with invoice → tags entered at IQC → GRN mapped → Stock In → repair pipeline",
        "steps": [
            ("Add GRN", "GRN post IQC → Add GRN",
             "GRN number is generated by the system. Lot numbers, GRN date, location, vendor and state, PO, invoice, vehicle, invoice price and quantities are required; tax is worked out from entity and vendor state.",
             [("E-Way Bill", "Number and date required only when Invoice Price is above ₹50,000", "info"),
              ("Same invoice on a live GRN", "Save refused", "danger"),
              ("Lot numbers", "Existing lot is linked, missing lot is created, lot in Trash is refused", "info")]),
            ("Enter tags at IQC", "Product IQC — Bulk Upload, manual IQC form, or OxyQC agent",
             "Each tag is created at IQC. A row that carries a valid GRN number (or an invoice that matches one GRN) takes that GRN's number, invoice, entity and location.",
             [("Valid GRN / invoice on the row", "Goes straight to Stock In", "success"),
              ("No GRN on the row", "Stays in IQC — listed under GRN Pending", "warning"),
              ("Wrong GRN / invoice, invoice on 2+ GRNs, RAM and Storage swapped", "Row skipped; downloadable file with the reason", "danger"),
              ("Tag already exists", "Duplicate review: Approve Move, Update / Update All, or Add Lot", "warning")]),
            ("GRN Pending for these Tag Numbers", "GRN post IQC → accordion",
             "Every tag at IQC with no GRN, filterable by Device Type, Entity, Invoice and PO; scanned tags are matched and ticked.",
             [("GRN Records → Pending for TRC", "Sending for Selling: back to IQC, GRN cleared · Sold to OxyPC: Stock In", "info")]),
            ("Map GRN", "GRN given at upload, or Map this GRN",
             "Tag takes the GRN number (entity defaults to OxyPC Computers), moves from IQC to Stock In and gets the default stock-in location.",
             [("GRN Stocked", "Tag is counted under the GRN and stays counted even after a later ReGRN", "success"),
              ("Yes As-Is", "Writes a Sub-Lot Number and Assigned To on every stocked tag", "info")]),
            ("Stock In", "Stock Inwards",
             "Tags wait in inventory, optionally grouped into a bucket / carton.",
             [("Move to L1/L2", "L1/L2 Repair, with a pending WorkID", "success"),
              ("Move to TRC Production", "Production Manager queue", "success")]),
            ("Production Manager", "Assign bucket / tag to a department",
             "Hands the work to the shop floor.",
             [("L1/L2 Repair", "Stage L1/L2", "success"),
              ("Stress Test", "Stage Stress Test", "success"),
              ("Cosmetic Repair", "Stage Cosmetic Received", "success")]),
            # 2026-11-09 (Pankaj): the rest of the device's life — sale, after-sale and scrap.
            ("Final QC → Ready to Sale", "Final QC Report",
             "After repair, stress test and cosmetic, Final QC records Pass or Fail and the tag moves on at once — no manual Move from a hold (2026-11-16; the hold step is still recorded for WorkID Status and Repair Summary).",
             [("Pass", "Straight to Ready to Sale", "success"),
              ("Fail (reason required)", "Hardware → L1/L2 (or TRC Production) · Software → Stress Test · Cosmetic → Cosmetic Received", "warning")]),
            # 2026-12-13: Pre-Sale QC and Internal Only sales.
            ("Pre-Sale QC", "Pre-Sale QC page (or Add Tag / Change Stage)",
             "A WorkID queue before the sale: adding a tag from any stage moves it to Ready to Sale and the Showroom. Mark Complete needs Pass or Fail; a completed tag can be sent round again with Start Again.",
             [("Pass", "Stays at Ready to Sale", "success"),
              ("Fail (Hardware / Software / Cosmetic)", "Routed like a Final QC fail", "warning")]),
            ("Sale & Gate Pass", "Ready to Sale → New Sale / New Tag Sale",
             "A Sale is created per tag (customer, invoice, payment mode, warranty) and the tag moves to Sold. The tag's invoice number becomes the sale invoice; invoices and challans use the Tax Invoice layout with Dispatch From and Ship To.",
             [("Blocked or wrong-entity tag", "Refused", "danger"),
              ("Internal Only (sister company)", "Sale and invoice saved, tag keeps its stage, no warranty; not on Gate Pass; a repeat internal sale needs a ReGRN first", "info"),
              ("Gate Pass → Confirm Exit", "Dispatched with transport details", "success")]),
            ("Customer Return", "Returns → Process Return (Internal / External Tag)",
             "Reason, complaint and condition are required; warranty (only if picked on the sale) decides if the repair is paid. The tag passes Stock In and lands on RMA Devices as Repair Pending, unassigned for Pick This (2026-11-27); it is also listed on Inventory Manager → Return Stock.",
             [("Manager approval", "Approve keeps the return · Reject (reason): tag back to Sold, off Return Stock — refused once repair has started", "warning"),
              ("RMA Devices", "Pick This → repair (Request to L3/L4 and back when needed) → Mark Complete = Ready", "success"),
              ("Return Stock", "Verify Payment → Ready to Dispatch (re-sale copied from the original) → Gate Pass → Return Complete", "success"),
              ("Only Stock In", "Return completed; tag stays in stock, no re-sale", "info")]),
            ("Replacement", "RMA Devices → Replace",
             "Replace Now is no longer on Process Return: the RMA engineer replaces. The customer's tag moves to IQC; a stock tag goes on as Ready and is listed on Return Stock with the customer's return (charges carried over, ₹0 re-sale).",
             [("Replacement tag", "A stock tag at Ready to Sale, not the returned tag", "info"),
              ("Replacement Scrap at L3/L4", "Replace first, then Verify on Scrap Products", "warning")]),
            ("Credit Note", "Returns → Credit Note tab, then Credit Note page",
             "Scan the tags and enter the Debit Note Number. Each tag goes through Return Received → Debit Note Verified → Verify Payment → Payment Invoice Done → Restock Pending → CN Complete.",
             [("Payment Invoice Done", "Old tag is closed as Sold at ₹0, Payment Mode Credit Note", "success"),
              ("CN Complete", "Return flag cleared", "success")]),
            ("Rentals", "Rentals → New Rental",
             "Only Ready to Sale tags can go on rent (RNT- record, start date, duration, price); they move to On Rent.",
             [("Rental Return", "Returns → Rental Return: Payment Due or Waive Off; tags back to Ready to Sale", "success"),
              ("Mark Paid", "Invoice / UTR number required", "info")]),
            ("Scrap from L3/L4", "L3/L4 Repair → Scrap",
             "Normal Scrap or Replacement Scrap with a Scrap Reason; the tag returns to L1/L2, where Back to Inventory sends it to Tags Scrapped (grade Scrap).",
             [("Replacement Scrap", "Replace (pick the replacement tag) before Verify", "warning"),
              ("Verify", "Tags go to Scrap for Sale under a new Scrap ID", "success"),
              ("Scrap for Sale → Sell", "Tags Sold; listed on Scrap Sale Report", "success")]),
            # 2026-12-06 (Pankaj): stage and location kept in step automatically.
            ("Location follows the stage", "Automatic, on every stage or location change",
             "Entering any repair stage (TRC Production, L1/L2, L3/L4, Stress, Cosmetic, Final QC, RMA) moves the tag to TRC Floor. Moving a tag to any Showroom location sets its stage. Each change is written to Stage History and the audit log.",
             [("Repair stage", "Location → TRC Floor (left alone if already there)", "success"),
              ("Moved to Showroom", "Stage → Ready to Sale, grade kept", "success"),
              ("Scrap for Sale moved to Showroom", "Stage kept, grade → Scrap", "warning"),
              ("Sold, Returned, RMA, Scrapped, On Rent", "Unchanged", "info")]),
        ],
    },
    {
        "key": "regrn",
        "title": "Flow 2 — Re-GRN (Item ReGRN)",
        "sub": "Move chosen tags onto another GRN — the tag number never changes",
        "steps": [
            ("Pick the tags", "Item ReGRN → Tag Numbers box or CSV",
             "Paste tag numbers or drop a CSV with a barcode column. Any live tag in any stage can be moved; matching ignores case.",
             [("Tag not found", "Reported, nothing moved", "danger"),
              ("Only a trashed copy exists", "Reported as in Trash, not moved", "danger")]),
            ("Change Entities", "Modal → Move tags to GRN",
             "Choose the target GRN (required), optionally attach an invoice PDF, and tick Change location only if the tags should also move (location pre-filled with the GRN's Location ID).",
             [("Target GRN has no entity", "Not selectable; server refuses it", "danger"),
              ("Correction", "Tags put on the wrong GRN stop counting in the other GRNs' Stocked number", "info")]),
            ("Apply", "Per tag",
             "The old GRN keeps the tag in its GRN Stocked count, then the tag takes the new GRN's number, invoice and entity. The stage never changes (Sold stays Sold).",
             [("Change location not ticked", "Every tag keeps its location", "info"),
              ("Ticked", "Tags move to the picked location (bin cleared); a Showroom location sets the stage by the Showroom rule", "success"),
              ("Tag in the repair line", "Keeps its TRC location even when ticked", "warning"),
              ("Rest of the lot", "Keeps its original GRN", "info")]),
            ("Recorded", "Tag history + audit",
             "A REGRN entry shows in the tag's movement history; one audit row per tag plus one for the batch.",
             [("GRN Stocked", "Tag now counts under the new GRN; the old GRN still counts it", "success")]),
            # 2026-11-09 (Pankaj): after ReGRN the tag follows the same flow as a New GRN tag.
            ("Continues in the pipeline", "From the tag's current stage",
             "Nothing else changes for the tag: it carries on exactly as in the New GRN flow — Stock In, L1/L2 → Stress → Cosmetic, L3/L4 if needed, Final QC, Ready to Sale.",
             [("Was Sold", "Stays Sold — the sister company sells it on (Internal Only sales)", "info"),
              ("Scrap at L3/L4", "Tags Scrapped → Scrap ID → Scrap sold", "danger")]),
            ("Sale & after-sale", "Same pages as New GRN",
             "Sale and Gate Pass, then Customer Return, Replacement, Credit Note and Rentals work the same way, now under the new GRN, invoice and entity.",
             [("Return / Replacement / Credit Note", "See the New GRN tab, steps 9–11", "info"),
              ("Rentals", "Ready to Sale → On Rent → back to Ready to Sale", "info")]),
        ],
    },
    {
        "key": "parts",
        "title": "Flow 3 — Spare Parts",
        "sub": "New part / Harvest part → Requests → Handover → Consumption · Part Sales for New parts",
        "steps": [
            ("New Part", "Parts GRN → New",
             "Vendor, PO, invoice, vehicle and quantities are required; tax is worked out on the server. Each line's physical qty goes into the part's New crate row (created if missing).",
             [("Stock type", "New", "success"),
              ("Line price", "Applied to every crate of that Part Name + Make + Model", "info")]),
            ("Harvest Part", "Parts Manager → Add Part → Add Harvest Part (or Upload Harvest)",
             "An internal Parts GRN (vendor Internal, PO Harvest) adds the qty to the part's Harvest crate row.",
             [("Price", "Lowest Parts GRN price for the same part; typed price only if it never came on a GRN", "info")]),
            ("Raise a request", "Device Profile → parts section",
             "An engineer raises New / Replace / Downgrade / Faulty for the tag at L1, L2 or L3; it is linked to the open WorkID and starts as Requested.",
             [("PNA", "Part Not Available can be marked on the tag", "warning"),
              ("Pre-Sale QC WorkID", "Shows under Pre-Sale IQC Requests", "info")]),
            ("Spare Parts Manager", "Parts Manager → Part Requests",
             "The manager decides each request.",
             [("Handover", "Pick New or Harvest crate; refused if the crate has less stock", "success"),
              ("Not In Stock", "Request closed as not in stock", "danger"),
              ("Procure", "Opens a Sourcing Request; Sales Manager closes it", "warning")]),
            ("Faulty parts", "Parts Manager → Faulty Request",
             "Faulty parts raised from the Device Profile.",
             [("Scrap", "Listed on Scrap Products → Scrapped Parts", "danger"),
              ("Warranty Replace → Received", "Qty added back to stock", "success")]),
            ("Consumption", "Device Profile → Validate Receiving",
             "The engineer confirms the part arrived (status Received). It shows on Parts Consumption and its cost (qty × unit price) counts in the device's P&L.",
             [("Past Final QC", "RAM / HDD spec is written to the device at once", "info")]),
            ("Part Sales (New parts)", "Ready to Sale Parts → Request → Parts Sale Request → New Parts Sale",
             "Only New parts can be sold: the list shows only New parts, and saving a Sale Request or a sale refuses any other part. A Sale Request (one pending per part) is approved or rejected; an approved request allows one sale.",
             [("Approved", "New Parts Sale: sale price, margin; sold qty goes up", "success"),
              ("Rejected", "Reason kept", "danger"),
              ("Listed on", "Spare Part Sales (export available)", "info")]),
        ],
    },
    # 2026-11-11 (Pankaj): Supplier Deal and Customer Deal — stage by stage, as pushed on 11 Nov.
    {
        "key": "supplier_deal",
        "title": "Flow 4 — Supplier Deal",
        "sub": "Lead → Pricing → Inspection → Pricing Approval → Quote → Negotiations → PO → Payment (Accounts) → Pickup → Won",
        "steps": [
            ("Lead Generated", "CRM → Supplier Deals → New",
             "Only an Active Supplier / Both account can be picked. Expected Close Date and From Entity (defaults to the creator's entity) are recorded.",
             [("Inactive account", "Not listed — finish KYC and Credit first", "danger")]),
            ("Pricing Added", "Deal page → Pricing card",
             "Saving the Pricing card records who priced the deal and when; the deal moves on.",
             [("Prices changed later", "Pricing Approval goes back to the same approver as Pending", "warning")]),
            ("Contacted → Inspection", "Deal page → Stage Progress",
             "Assign to Inspection; the inspector uploads the Inspection Report on Activity Board → Supplier Deals.",
             [("Report uploaded", "Inspection Done — deal moves to Pricing Approval", "success")]),
            ("Pricing Approval", "Activity Board → Pricing Approvals",
             "One Level 1 approval by the assigned approver (or admin).",
             [("Approved", "Moves to Quote", "success"),
              ("Rejected", "Stays here with the remark; reprice to send it back as Pending", "danger")]),
            ("Quote", "Deal page → Stage Progress",
             "Quote document (QT-DEAL-<MMYYYY><NNNN>) plus Level 1 and Level 2 approvals.",
             [("Both levels approved", "Moves to Negotiations", "success")]),
            ("Negotiations", "Activity Board → Negotiation",
             "Updated Quote document and a Level 1 approval.",
             [("Approved", "Moves to Purchase Order", "success"),
              ("Rejected", "Back to Pricing Approval; Quote levels must be approved again", "danger")]),
            ("Purchase Order", "Generate PO from the deal · Accounts → Purchase Order card",
             "Level 1 only. Verify on the Accounts page or Issue on the PO page does the same three things: PO Verified, PO Issued, stage Done.",
             [("Whichever comes first", "Does all three; the other has nothing left to do", "info")]),
            ("Payment", "Stage Progress → Level 1 request · Accounts → Supplier Payment card / page",
             "Assigning the Payment approver puts the request in Accounts as Pending, with the PO amount filled in.",
             [("Verify", "Complete Payment (date, amount, UTR, mode, snapshot) → payment Verified, stage Done", "success"),
              ("Reject", "Reason required; shown on the deal and the Rejected tab", "danger")]),
            ("Stock Received", "Stage Progress → Assign to Inventory · CRM → Pickup Process",
             "Assigning a user starts the pickup: Created → Scheduled → In-progress → Completed → In-transit → Received. The deal is linked to its Lot.",
             [("Move on", "Assignee (or a manager) moves the pickup one step with an optional note", "info")]),
            ("Close", "Deal page → Next Stage",
             "Closed — Won, or Closed — Lost with a reason at any point.",
             [("Won", "Deal closed", "success"), ("Lost", "Reason recorded", "danger")]),
        ],
    },
    {
        "key": "customer_deal",
        "title": "Flow 5 — Customer Deal",
        "sub": "Lead → Pricing → Screening → Pricing Approval → Quote (SO auto) → Negotiations → Sales Order → Payment (Accounts) → Handover → Won",
        "steps": [
            ("Lead Generated", "CRM → Customer Deals → New",
             "Only an Active Buyer / Both account can be picked. From Entity defaults to the creator's entity.",
             [("Inactive account", "Not listed — finish KYC and Credit first", "danger")]),
            ("Pricing Added", "Deal page → Pricing card",
             "Saving the Pricing card records who priced the deal and when.",
             [("Prices changed later", "Pricing Approval goes back to the same approver as Pending", "warning")]),
            ("Contacted → Screening", "Deal page → Stage Progress",
             "Assign to Screening; the user uploads the Screening Report on Activity Board → Customer Deals.",
             [("Report uploaded", "Moves to Pricing Approval", "success")]),
            ("Pricing Approval", "Activity Board → Pricing Approvals",
             "One Level 1 approval.",
             [("Approved", "Moves to Quote", "success"), ("Rejected", "Reprice to send it back as Pending", "danger")]),
            ("Quote", "CRM → Quotes · Deal page → Stage Progress",
             "The latest quote (QT-DEAL number) is the stage document. Level 1 and Level 2 approvals, in either order.",
             [("Both levels approved", "Sales Order created automatically (SO-<year>-NNNN) from the quote", "success")]),
            ("Negotiations", "Activity Board → Negotiation",
             "Updated Quote document and a Level 1 approval.",
             [("Approved", "Moves to Sales Order", "success"),
              ("Rejected", "Back to Pricing Approval; Quote levels must be approved again", "danger")]),
            ("Sales Order", "Accounts → Sales Order card",
             "Level 1 only, plus the customer PO document.",
             [("Approved", "Moves to Payment", "success")]),
            ("Payment", "Stage Progress → Level 1 request · Accounts → Customer Payment card / page",
             "Assigning the Payment approver puts the request in Accounts as Pending, with the SO amount filled in.",
             [("Verify", "Complete Payment (date, amount, UTR, mode, snapshot) → receipt Verified, stage Done", "success"),
              ("Reject", "Reason required", "danger")]),
            ("Stock Handover", "Stage Progress → Assign to Inventory · CRM → Pickup Process",
             "Assigning a user starts the pickup: Created → Scheduled → Completed → Handover.",
             [("Move on", "Assignee (or a manager) moves the pickup one step with an optional note", "info")]),
            ("Close", "Deal page → Next Stage",
             "Closed — Won, or Closed — Lost with a reason.",
             [("Won", "Deal closed", "success"), ("Lost", "Reason recorded", "danger")]),
        ],
    },
]


# Flow diagrams (2026-11-04): a swimlane per page / section above each flow's
# step cards. Nodes: (id, lane index, column, row in lane, label, kind) with
# kind = step | decision | ok | warn | bad | end. Edges: (from, to, label).
WORKFLOW_DIAGRAMS = {
    # Detailed (2026-11-04, Pankaj asked for more detail): every decision and
    # outcome from the step journey below, plus where the tag goes after.
    "new_grn": {
        "lanes": [("GRN post IQC", "bi-receipt"), ("Product IQC", "bi-clipboard-check"),
                  ("Stock Inwards", "bi-box-arrow-in-down"), ("Production Manager", "bi-diagram-3"),
                  ("Repair & Production", "bi-tools"), ("Final QC & Sales", "bi-patch-check"),
                  # 2026-11-09 (Pankaj): after-sale, rentals and scrap from L3/L4
                  ("Returns & Credit Note", "bi-arrow-return-left"), ("Rentals", "bi-calendar-range"),
                  ("Scrap", "bi-trash3")],
        "nodes": [
            ("grn", 0, 0, 0, "Add GRN|auto no., invoice, PO", "step"),
            ("ewb", 0, 1, 1, "E-Way Bill|if price > ₹50,000", "warn"),
            ("inv", 0, 1, 0, "Invoice on|live GRN?", "decision"),
            ("refuse", 0, 2, 1, "Save refused|duplicate invoice", "bad"),
            ("lots", 0, 2, 0, "Lots linked|missing lot created", "step"),
            ("tags", 1, 3, 0, "Enter tags|Upload / form / OxyQC", "step"),
            ("chk", 1, 4, 0, "Row|valid?", "decision"),
            ("dup", 1, 5, 1, "Duplicate review|Move · Update · Add Lot", "warn"),
            ("skip", 1, 5, 2, "Row skipped|reason file", "bad"),
            ("pend", 0, 5, 0, "GRN Pending|filter & scan tags", "warn"),
            ("trc", 0, 6, 0, "Pending|for TRC?", "decision"),
            ("sell", 0, 7, 1, "Send for Selling|back to IQC, GRN cleared", "warn"),
            ("map", 0, 7, 0, "Map GRN|GRN Stocked", "step"),
            ("stock", 2, 8, 0, "Stock In|default location", "step"),
            ("asis", 2, 8, 1, "As-Is lot|Sub-Lot + Assigned To", "warn"),
            ("pm", 3, 9, 0, "Assign bucket|to a department", "step"),
            ("l12", 4, 10, 0, "L1/L2 Repair|pending WorkID", "ok"),
            ("stress", 4, 10, 1, "Stress Test", "ok"),
            ("cos", 4, 10, 2, "Cosmetic|& Paint", "ok"),
            ("fqc", 5, 11, 0, "Final QC|Pass → Ready · Fail → by reason", "step"),
            ("rts", 5, 12, 0, "Ready to Sale", "ok"),
            ("l34", 4, 11, 1, "L3/L4 Repair|or scrap", "step"),
            ("sale", 5, 13, 0, "New Sale|invoice, warranty", "step"),
            ("gate", 5, 14, 0, "Gate Pass|Confirm Exit", "end"),
            ("ret", 6, 14, 0, "Process Return|Internal / External", "warn"),
            ("rpl", 6, 14, 1, "Replace (RMA)|stock tag sold ₹0", "warn"),
            ("cn", 6, 14, 4, "Credit Note|Debit Note No.", "warn"),
            ("rstk", 6, 15, 0, "RMA Devices|Repair Pending", "step"),
            ("appr", 6, 15, 2, "Manager|approves?", "decision"),
            ("cnst", 6, 15, 4, "CN stages|verify → pay invoice", "step"),
            ("aok", 6, 16, 2, "Approved|return kept", "ok"),
            ("arej", 6, 16, 3, "Rejected|back to Sold", "bad"),
            ("cnok", 6, 16, 4, "CN Complete|old tag sold ₹0", "end"),
            ("rfix", 6, 16, 0, "RMA repair|Ready → verify payment", "step"),
            ("ronly", 6, 16, 1, "Only Stock In|Stocked In", "ok"),
            ("rdone", 6, 17, 0, "Ready to Dispatch|re-sale → Gate Pass", "end"),
            ("rent", 7, 13, 0, "On Rent|RNT- record", "warn"),
            ("rret", 7, 14, 0, "Rental Return|Payment Due / Waive Off", "step"),
            ("rback", 7, 15, 0, "Back to|Ready to Sale", "ok"),
            ("sdec", 8, 12, 0, "Scrap at L3/L4|Normal / Replacement", "bad"),
            ("binv", 8, 13, 0, "Back to Inventory|L1/L2 page", "step"),
            ("tsc", 8, 14, 0, "Tags Scrapped|Replace · Verify", "warn"),
            ("sid", 8, 15, 0, "Scrap ID|Scrap for Sale", "step"),
            ("ssold", 8, 16, 0, "Scrap sold|Scrap Sale Report", "end"),
        ],
        "edges": [("grn", "inv", ""), ("grn", "ewb", "Invoice > ₹50k"), ("inv", "refuse", "Yes"),
                  ("inv", "lots", "No"), ("lots", "tags", ""), ("tags", "chk", ""),
                  ("chk", "pend", "No GRN"), ("chk", "dup", "Tag exists"), ("chk", "skip", "Wrong GRN / RAM-SSD swap"),
                  ("chk", "stock", "Valid GRN"), ("pend", "trc", ""), ("trc", "map", "Sold to OxyPC"),
                  ("trc", "sell", "Selling"), ("map", "stock", ""), ("map", "asis", "Yes As-Is"),
                  ("stock", "l12", "Move to L1/L2"), ("stock", "pm", "TRC Production"),
                  ("pm", "l12", ""), ("pm", "stress", ""), ("pm", "cos", ""),
                  ("l12", "stress", ""), ("stress", "cos", "Pass"), ("cos", "fqc", ""), ("fqc", "rts", "Pass"),
                  ("l12", "l34", "L3/L4 needed"), ("rts", "sale", ""), ("sale", "gate", ""),
                  ("sale", "ret", "Customer return"), ("ret", "rpl", "Replace on RMA"), ("sale", "cn", "Credit Note"),
                  ("ret", "rstk", ""), ("ret", "appr", ""), ("appr", "aok", "Approve"), ("appr", "arej", "Reject"),
                  ("rstk", "rfix", "Pick This"), ("rstk", "ronly", "Only Stock In"), ("rfix", "rdone", ""),
                  ("cn", "cnst", ""), ("cnst", "cnok", ""),
                  ("rts", "rent", "Rental"), ("rent", "rret", ""), ("rret", "rback", ""),
                  ("l34", "sdec", "Scrap"), ("sdec", "binv", ""), ("binv", "tsc", ""), ("tsc", "sid", "Verify"),
                  ("sid", "ssold", "Sell")],
    },
    "regrn": {
        "lanes": [("Item ReGRN", "bi-arrow-left-right"), ("Move-to-GRN modal", "bi-window-stack"),
                  ("Tag record", "bi-upc-scan"), ("Location", "bi-geo-alt"), ("History & Audit", "bi-journal-text"),
                  # 2026-11-09 (Pankaj): after ReGRN the tag follows the New GRN flow
                  ("Pipeline (as New GRN)", "bi-tools"), ("Sales & After Sale", "bi-cart-check"), ("Scrap", "bi-trash3")],
        "nodes": [
            ("pick", 0, 0, 0, "Pick tags|paste or CSV, any stage", "step"),
            ("found", 0, 1, 0, "Found &|live?", "decision"),
            ("rep", 0, 2, 0, "Reported|not found / in Trash", "bad"),
            ("grn", 1, 2, 0, "Choose target GRN|required", "step"),
            ("ent", 1, 3, 0, "GRN has|entity?", "decision"),
            ("refuse", 1, 4, 1, "Refused|not selectable", "bad"),
            ("pdf", 1, 4, 0, "Invoice PDF|optional", "step"),
            ("apply", 1, 5, 0, "Apply|per tag", "step"),
            ("old", 2, 6, 0, "Old GRN keeps|its Stocked count", "ok"),
            ("takes", 2, 7, 0, "Takes new GRN|no., invoice, entity", "step"),
            ("sold", 2, 8, 0, "Was it|Sold?", "decision"),
            ("rts", 2, 9, 0, "Ready to Sale|old sale kept", "warn"),
            ("same", 2, 9, 1, "Stage unchanged", "ok"),
            ("loc", 3, 8, 0, "Moves to GRN|location, bin cleared", "step"),
            ("hist", 4, 10, 0, "REGRN in history|audit: tag + batch", "step"),
            ("cont", 5, 11, 0, "Continues from|its current stage", "step"),
            ("pipe", 5, 12, 0, "Stock In → L1/L2|Stress → Cosmetic", "ok"),
            ("l34", 5, 12, 1, "L3/L4 Repair|or scrap", "step"),
            ("fqc", 5, 13, 0, "Final QC|Pass", "step"),
            ("rts2", 6, 14, 0, "Ready to Sale", "ok"),
            ("sale", 6, 15, 0, "New Sale|→ Gate Pass", "step"),
            ("rent", 6, 15, 1, "Rentals|back to Ready to Sale", "warn"),
            ("after", 6, 16, 0, "Return · Replacement|Credit Note", "end"),
            ("scr", 7, 13, 0, "Tags Scrapped|Scrap ID → sold", "bad"),
        ],
        "edges": [("pick", "found", ""), ("found", "rep", "No"), ("found", "grn", "Yes"),
                  ("grn", "ent", ""), ("ent", "refuse", "No"), ("ent", "pdf", "Yes"), ("pdf", "apply", ""),
                  ("apply", "old", ""), ("old", "takes", ""), ("takes", "sold", ""),
                  ("takes", "loc", "GRN has location"), ("sold", "rts", "Yes"), ("sold", "same", "No"),
                  ("rts", "hist", ""), ("same", "hist", ""), ("loc", "hist", ""),
                  ("hist", "cont", ""), ("cont", "pipe", ""), ("pipe", "l34", "L3/L4 needed"), ("pipe", "fqc", ""),
                  ("fqc", "rts2", "Pass"), ("rts", "rts2", "sell again"), ("rts2", "sale", ""), ("rts2", "rent", "Rental"),
                  ("sale", "after", ""), ("l34", "scr", "Scrap")],
    },
    # 2026-11-09 (Pankaj): Spare Parts — new / harvest stock, requests, consumption, part sales
    "parts": {
        # Lane order keeps every arrow clear of other boxes (2026-11-09).
        "lanes": [("Parts GRN / Part Master", "bi-box-seam"), ("Part Sales (New parts)", "bi-cart-check"),
                  ("Parts Manager — Requests", "bi-person-gear"), ("Engineer (Device Profile)", "bi-tools"),
                  ("Consumption & Cost", "bi-graph-down"), ("Faulty & Sourcing", "bi-exclamation-triangle")],
        "nodes": [
            ("grn", 0, 0, 0, "Parts GRN|vendor, invoice, PO", "step"),
            ("harv", 0, 0, 1, "Add Harvest Part|internal GRN", "step"),
            ("newstk", 0, 1, 0, "New stock|New crate row", "ok"),
            ("harvstk", 0, 1, 1, "Harvest stock|lowest GRN price", "ok"),
            ("rtsp", 1, 2, 0, "Ready to Sale Parts|New parts only", "step"),
            ("psr", 1, 3, 0, "Sale Request|pending", "warn"),
            ("papp", 1, 4, 0, "Approved?", "decision"),
            ("psale", 1, 5, 0, "New Parts Sale|one per approval", "ok"),
            ("prej", 1, 5, 1, "Rejected|reason kept", "bad"),
            ("psold", 1, 6, 0, "Spare Part Sales|sold qty up", "end"),
            ("req", 3, 2, 0, "Raise request|on the tag", "step"),
            ("pna", 3, 2, 1, "PNA|part not available", "warn"),
            ("type", 2, 3, 0, "Faulty|request?", "decision"),
            ("act", 2, 4, 0, "Manager|decides", "decision"),
            ("hand", 2, 5, 0, "Handover|New or Harvest crate", "ok"),
            ("nis", 2, 5, 1, "Not In Stock", "bad"),
            ("recv", 3, 6, 0, "Validate Receiving|status Received", "step"),
            ("cons", 4, 7, 0, "Parts Consumption|tag × part", "ok"),
            ("cost", 4, 8, 0, "Parts cost|in device P&L", "end"),
            ("fault", 5, 4, 1, "Faulty Request|tab", "warn"),
            ("proc", 5, 5, 0, "Procure|Sourcing Request", "warn"),
            ("fscrap", 5, 5, 1, "Scrap|Scrapped Parts", "bad"),
            ("fwar", 5, 5, 2, "Warranty Replace|received → stock", "ok"),
            ("srcc", 5, 6, 0, "Sales Manager|closes sourcing", "step"),
        ],
        "edges": [("grn", "newstk", ""), ("harv", "harvstk", ""), ("newstk", "req", "stock"), ("harvstk", "req", ""),
                  ("req", "pna", "Mark PNA"), ("req", "type", ""), ("type", "act", "No"), ("type", "fault", "Yes"),
                  ("act", "hand", "In stock"), ("act", "nis", "Not in stock"), ("act", "proc", "Procure"),
                  ("fault", "fscrap", "Scrap"), ("fault", "fwar", "Warranty"), ("proc", "srcc", ""),
                  ("hand", "recv", ""), ("recv", "cons", ""), ("cons", "cost", ""),
                  ("newstk", "rtsp", "New only"), ("rtsp", "psr", "Request"), ("psr", "papp", ""),
                  ("papp", "psale", "Yes"), ("papp", "prej", "No"), ("psale", "psold", "")],
    },
    # 2026-11-11 (Pankaj): Supplier Deal / Customer Deal — forward arrows only; a
    # Negotiation rejection is a box ("Back to Pricing Approval") rather than a loop.
    "supplier_deal": {
        "lanes": [("Deal — Stage Progress", "bi-kanban"), ("Activity Board", "bi-clipboard-check"),
                  ("Accounts", "bi-bank"), ("Purchase Order page", "bi-file-earmark-text"),
                  ("Pickup Process", "bi-truck"), ("Inventory — GRN / Lot", "bi-box-seam")],
        "nodes": [
            ("lead", 0, 0, 0, "Lead Generated|Active supplier only", "step"),
            ("price", 0, 1, 0, "Pricing Added|Pricing card saved", "step"),
            ("cont", 0, 2, 0, "Contacted", "step"),
            ("insp", 0, 3, 0, "Inspection|Assign inspector", "step"),
            ("rep", 1, 4, 0, "Inspection Report|uploaded", "ok"),
            ("papp", 1, 5, 0, "Pricing|approved?", "decision"),
            ("prej", 1, 6, 1, "Rejected|reprice → Pending", "bad"),
            ("quote", 0, 6, 0, "Quote|Level 1 + Level 2", "step"),
            ("neg", 1, 7, 0, "Negotiation|approved?", "decision"),
            ("back", 1, 8, 1, "Back to|Pricing Approval", "bad"),
            ("po", 0, 8, 0, "Purchase Order|generated from deal", "step"),
            ("pol1", 2, 9, 0, "PO Level 1|Verify on card", "step"),
            ("issue", 3, 9, 0, "Issue PO", "step"),
            ("podone", 2, 10, 0, "PO Verified + Issued|stage Done", "ok"),
            ("pay", 0, 11, 0, "Payment|Level 1 request", "step"),
            ("payv", 2, 12, 0, "Accounts|verifies?", "decision"),
            ("payok", 2, 13, 0, "Complete Payment|UTR · snapshot", "ok"),
            ("payrej", 2, 13, 1, "Rejected|reason kept", "bad"),
            ("recv", 0, 14, 0, "Stock Received|Assign to Inventory", "step"),
            ("pk1", 4, 15, 0, "Pickup Created|→ Scheduled", "step"),
            ("pk2", 4, 16, 0, "In-progress → Completed|→ In-transit", "warn"),
            ("pk3", 4, 17, 0, "Received", "ok"),
            ("lot", 5, 17, 0, "Link Lot|GRN / Lot", "step"),
            ("won", 0, 18, 0, "Closed — Won|or Lost with reason", "end"),
        ],
        "edges": [("lead", "price", ""), ("price", "cont", ""), ("cont", "insp", ""), ("insp", "rep", ""),
                  ("rep", "papp", ""), ("papp", "quote", "Approved"), ("papp", "prej", "Rejected"),
                  ("quote", "neg", "L1 + L2"), ("neg", "po", "Approved"), ("neg", "back", "Rejected"),
                  ("po", "pol1", ""), ("po", "issue", ""), ("pol1", "podone", "Verify"), ("issue", "podone", "Issue"),
                  ("podone", "pay", ""), ("pay", "payv", ""), ("payv", "payok", "Verify"), ("payv", "payrej", "Reject"),
                  ("payok", "recv", ""), ("recv", "pk1", "assigned"), ("pk1", "pk2", ""), ("pk2", "pk3", ""),
                  ("recv", "lot", ""), ("pk3", "won", ""), ("lot", "won", "")],
    },
    "customer_deal": {
        "lanes": [("Deal — Stage Progress", "bi-kanban"), ("Activity Board", "bi-clipboard-check"),
                  ("Accounts", "bi-bank"), ("Sales Order", "bi-receipt"), ("Pickup Process", "bi-truck")],
        "nodes": [
            ("lead", 0, 0, 0, "Lead Generated|Active buyer only", "step"),
            ("price", 0, 1, 0, "Pricing Added|Pricing card saved", "step"),
            ("cont", 0, 2, 0, "Contacted", "step"),
            ("scr", 0, 3, 0, "Screening|Assign user", "step"),
            ("rep", 1, 4, 0, "Screening Report|uploaded", "ok"),
            ("papp", 1, 5, 0, "Pricing|approved?", "decision"),
            ("prej", 1, 6, 1, "Rejected|reprice → Pending", "bad"),
            ("quote", 0, 6, 0, "Quote|L1 + L2, either order", "step"),
            ("soauto", 3, 7, 0, "Sales Order|created automatically", "ok"),
            ("neg", 1, 7, 0, "Negotiation|approved?", "decision"),
            ("back", 1, 8, 1, "Back to|Pricing Approval", "bad"),
            ("so", 0, 8, 0, "Sales Order stage|customer PO file", "step"),
            ("sol1", 2, 9, 0, "SO Level 1|Verify on card", "step"),
            ("pay", 0, 10, 0, "Payment|Level 1 request", "step"),
            ("payv", 2, 11, 0, "Accounts|verifies?", "decision"),
            ("payok", 2, 12, 0, "Complete Payment|UTR · snapshot", "ok"),
            ("payrej", 2, 12, 1, "Rejected|reason kept", "bad"),
            ("recv", 0, 13, 0, "Stock Handover|Assign to Inventory", "step"),
            ("pk1", 4, 14, 0, "Pickup Created|→ Scheduled", "step"),
            ("pk2", 4, 15, 0, "Completed|→ Handover", "ok"),
            ("won", 0, 16, 0, "Closed — Won|or Lost with reason", "end"),
        ],
        "edges": [("lead", "price", ""), ("price", "cont", ""), ("cont", "scr", ""), ("scr", "rep", ""),
                  ("rep", "papp", ""), ("papp", "quote", "Approved"), ("papp", "prej", "Rejected"),
                  ("quote", "soauto", "L1 + L2"), ("quote", "neg", ""), ("neg", "so", "Approved"),
                  ("neg", "back", "Rejected"), ("so", "sol1", ""), ("sol1", "pay", "Approved"),
                  ("pay", "payv", ""), ("payv", "payok", "Verify"), ("payv", "payrej", "Reject"),
                  ("payok", "recv", ""), ("recv", "pk1", "assigned"), ("pk1", "pk2", ""), ("pk2", "won", "")],
    },
}

_DG = {"label_w": 150, "col_w": 172, "node_w": 136, "node_h": 46, "row_h": 58, "pad": 10}


def _diagram_layout(d: dict) -> dict:
    """Coordinates for the SVG: lanes (y, h), nodes (x, y, w, h, lines), edges (path, label x/y)."""
    g = _DG
    rows = [1] * len(d["lanes"])
    for _id, lane, _c, row, *_ in d["nodes"]:
        rows[lane] = max(rows[lane], row + 1)
    lanes, y = [], 0
    for i, (name, icon) in enumerate(d["lanes"]):
        h = rows[i] * g["row_h"] + g["pad"] * 2
        lanes.append({"name": name, "icon": icon, "y": y, "h": h, "alt": i % 2})
        y += h
    ncols = max(n[2] for n in d["nodes"]) + 1
    width, height = g["label_w"] + ncols * g["col_w"] + 10, y
    nodes = {}
    for nid, lane, col, row, label, kind in d["nodes"]:
        w = g["node_w"]
        x = g["label_w"] + col * g["col_w"] + (g["col_w"] - w) / 2
        ny = lanes[lane]["y"] + g["pad"] + row * g["row_h"] + (g["row_h"] - g["node_h"]) / 2
        nodes[nid] = {"id": nid, "x": x, "y": ny, "w": w, "h": g["node_h"], "kind": kind,
                      "lines": label.split("|"), "cx": x + w / 2, "cy": ny + g["node_h"] / 2}
    edges, elbows = [], {}
    for a, b, label in d["edges"]:
        A, B = nodes[a], nodes[b]
        if B["x"] > A["x"] + 1:                       # forward: right side -> left side, elbow
            x1, y1, x2, y2 = A["x"] + A["w"], A["cy"], B["x"], B["cy"]
            if A["kind"] == "decision":
                x1 = A["cx"] + 34                      # diamond tip
            if B["kind"] == "decision":
                x2 = B["cx"] - 34
            if abs(y1 - y2) > 1:
                k = elbows.get(a, 0)
                elbows[a] = k + 1
                mx = x1 + 8 + 6 * k                    # each elbow from one node gets its own lane
            else:
                mx = (x1 + x2) / 2
            path = f"M{x1:.0f},{y1:.0f} H{mx:.0f} V{y2:.0f} H{x2 - 2:.0f}"
            lx, ly, anchor = x2 - 6, y2 - 5, "end"       # label just before the arrowhead
        else:                                          # same column: vertical
            x1, x2 = A["cx"], B["cx"]
            y1, y2 = (A["y"] + A["h"], B["y"]) if B["y"] > A["y"] else (A["y"], B["y"] + B["h"])
            path = f"M{x1:.0f},{y1:.0f} V{y2:.0f}"
            lx, ly, anchor = x1 + 5, (y1 + y2) / 2, "start"
        edges.append({"path": path, "label": label, "lx": lx, "ly": ly, "anchor": anchor})
    return {"lanes": lanes, "nodes": list(nodes.values()), "edges": edges, "w": width, "h": height,
            "label_w": g["label_w"]}


for _f in WORKFLOW_FLOWS:
    if _f.get("key") in WORKFLOW_DIAGRAMS:
        _f["diagram"] = _diagram_layout(WORKFLOW_DIAGRAMS[_f["key"]])
    _FLOWS_BY_KEY[_f["key"]] = _f


# ── Stage Workflows tab — per-stage-transition detail + download ─────────────
# Each entry: key, title, stages (ordered list of stage names), and a detail
# block describing what actually happens at each hop (used both on-screen in
# the "Create Detail Workflow" modal and in the downloaded text file).
STAGE_WORKFLOWS = [  # rewritten 2026-11-04; after-sale, spare parts and CRM groups added 2026-11-09
    # ── Device pipeline ──
    {
        "key": "new_grn", "group": "Device pipeline",
        "title": "New GRN → IQC → Stock In",
        "stages": ["GRN", "IQC", "Stock In"],
        "detail": [
            ("Add GRN", "GRN post IQC → Add GRN. GRN number generated by the system; E-Way Bill required only above ₹50,000 invoice price; a duplicate live invoice is refused; lot numbers are linked or created."),
            ("IQC", "Tags enter through Bulk Upload, the manual IQC form or the OxyQC agent. A row with a valid GRN / invoice goes straight to Stock In; a row without a GRN stays in IQC; bad rows are skipped with a reason file; existing tags go to duplicate review."),
            ("Map GRN", "Tags in GRN Pending get their GRN (at upload or via Map this GRN) and move IQC → Stock In. GRN Stocked counts them and keeps the count after any ReGRN."),
            ("Stock In", "Move to L1/L2 or to TRC Production; Production Manager assigns L1/L2, Stress Test or Cosmetic Received."),
            ("Onward", "Repair → Stress Test → Cosmetic → Final QC → Ready to Sale → Sold; after the sale the tag can come back as a Return, Replacement or Credit Note, or go On Rent (see After sale)."),
        ],
    },
    {
        "key": "regrn", "group": "Device pipeline",
        "title": "Re-GRN (Item ReGRN)",
        "stages": ["Any stage", "New GRN", "Same stage (Sold stays Sold)"],
        "detail": [
            ("Pick tags", "Paste or upload tag numbers; any live tag in any stage qualifies. Not found or trashed tags are reported and not moved."),
            ("Choose GRN", "Change Entities → Move tags to GRN (must have an entity); invoice PDF optional."),
            ("Apply", "Old GRN keeps the tag in GRN Stocked; tag takes the new GRN number, invoice, entity and GRN location. Tag number never changes."),
            ("Stage", "Every tag keeps its stage, Sold included (2026-11-18: the sister company sells it on with an Internal Only sale). Change location is optional; a repair-line tag keeps its TRC location. A REGRN entry is added to the tag history."),
            ("Onward", "The tag carries on from its stage exactly as in New GRN — repair, scrap at L3/L4, sale, return, replacement, credit note and rentals all work the same under the new GRN."),
        ],
    },
    {
        "key": "repair", "group": "Device pipeline",
        "title": "L1/L2 ↔ L3/L4 Repair",
        "stages": ["L1/L2", "L3/L4", "L1/L2", "Stress Test"],
        "detail": [
            ("L1/L2 Repair", "Engineer works the tag; parts requested against it (see Spare parts). Mark Complete is blocked while PNA parts are open."),
            ("Request L3/L4", "Escalates to L3/L4 with an L3L4 WorkID."),
            ("L3/L4 Complete", "Complete sends the tag back to L1/L2 (Returned from L3/L4); a customer return (Customer Return badge) goes back to RMA Devices."),
            ("L3/L4 Scrap", "Normal or Replacement Scrap with a reason; the tag returns to L1/L2 and Back to Inventory moves it to Tags Scrapped (see Scrap from L3/L4)."),
            ("Mark Complete", "L1/L2 → Stress Test with a STRS WorkID. Exception: a customer return (Return for Repair / external tag) goes straight back to Sold."),
        ],
    },
    {
        "key": "stress", "group": "Device pipeline",
        "title": "Stress Test",
        "stages": ["Stress Test", "Cosmetic Received", "L1/L2 (fail)"],
        "detail": [
            ("Stress Test", "Tag is tested against its STRS WorkID."),
            ("Pass", "Complete to Paint → Cosmetic Received."),
            ("Fail", "Back to L1/L2 (or a chosen stage from the QC page). The 3rd fail is flagged as recommend scrap."),
        ],
    },
    {
        "key": "cosmetic", "group": "Device pipeline",
        "title": "Cosmetic & Paint",
        "stages": ["Cosmetic Received", "Cleaning", "Putty", "Dry Sanding", "Masking", "Painting", "Water Sanding", "Cosmetic Completed", "Final QC"],
        "detail": [
            ("Forward Move", "Each step is moved on with an assignee: Received → Cleaning → Putty → Dry Sanding → Masking → Painting → Water Sanding → Completed → Final QC."),
            ("Skip Cosmetic", "Any cosmetic step can jump straight to Final QC."),
            ("Fail", "Fail on Received, Cleaning, Water Sanding or Completed sends the tag to L1/L2."),
            ("Paint Fail", "Fail on Water Sanding sends it back to Painting."),
        ],
    },
    {
        "key": "final_qc", "group": "Device pipeline",
        "title": "Final QC → Ready to Sale",
        "stages": ["Final QC", "Ready to Sale (Pass) / by Failure Reason (Fail)"],
        "detail": [
            ("Final QC", "Inspector records Pass or Fail (Fail needs a reason). The tag moves on at once (2026-11-16); the Pass / Fail hold step is still recorded, so WorkID Status and Repair Summary counts are unchanged."),
            ("Pass", "Straight to Ready to Sale."),
            ("Fail", "Routed by failure reason: Hardware → L1/L2 (or TRC Production when no engineer resolves), Software → Stress Test, Cosmetic → Cosmetic Received."),
            ("Older holds", "Tags still in Pass Hold / Fail Hold from before the change keep their Move buttons."),
        ],
    },
    {
        "key": "ready_sold", "group": "Device pipeline",
        "title": "Ready to Sale → Sold",
        "stages": ["Ready to Sale", "Pre-Sale QC", "Sold"],
        "detail": [
            ("Ready to Sale", "Listed on Ready for Sale (Tags / Lots, Models as Card or Table). Pre-Sale QC is a WorkID queue: adding a tag from any stage moves it to Ready to Sale + Showroom; Mark Complete needs Pass or Fail — a Fail asks Hardware / Software / Cosmetic and routes like Final QC; Start Again sends a completed tag round again."),
            ("Blocked / On Hold", "A flag, not a stage: a blocked tag cannot be sold."),
            ("Sold", "New Tag Sale creates the sale record. A sale is allowed from any stage unless the tag is blocked. Internal Only (sister company): sale and invoice saved, the tag keeps its stage, warranty none, left out of Gate Pass and Sales Coordinator."),
            ("Gate Pass", "Confirm Exit dispatches the sold tags with transport details."),
        ],
    },
    # ── After sale ──
    {
        "key": "customer_return", "group": "After sale",
        "title": "Customer Return → RMA Devices",
        "stages": ["Sold", "RMA Devices (Repair Pending)", "Ready", "Ready to Dispatch", "Sold"],
        "detail": [
            ("Process Return", "Returns → Internal Tag (a tag we sold) or External Tag (walk-in). Reason, complaint and condition are required; warranty (only when picked on the sale) decides if the repair is paid. The tag passes Stock In and lands on RMA Devices as Repair Pending, unassigned (2026-11-27); Inventory Manager → Return Stock lists it."),
            ("Manager approval", "Approve keeps the return. Reject (reason required): the tag goes back to Sold and leaves Return Stock (Return Rejected) — refused once repair has started."),
            ("RMA Devices", "Pick This, repair, request parts; Request to L3/L4 and the tag comes back to RMA on L3/L4 Mark Complete. Mark Complete = Ready. Return Stock shows a tag still on L1/L2, L3/L4 or RMA as Repair Pending."),
            ("Only Stock In", "From Return Stock: return completed, tag stays in stock, no re-sale."),
            ("Verify Payment → Ready to Dispatch", "A receipt number is required when a paid repair cost is due; Ready to Dispatch is refused until payment is verified, then a new sale copied from the original is created and the tag shows on Gate Pass → Return Complete."),
        ],
    },
    {
        "key": "replacement", "group": "After sale",
        "title": "Replacement",
        "stages": ["Returned tag on RMA Devices", "Replace", "Customer tag → IQC", "Stock tag → Sold (₹0)"],
        "detail": [
            ("Replace on RMA Devices", "Replace Now is no longer on Process Return (2026-11-27): the RMA engineer picks a stock tag at Ready to Sale (not the returned tag) and uses Replace."),
            ("Replacement sale", "The stock tag goes on as Ready and is listed on Return Stock with the customer's return — charges carried over, re-sold to the same customer at ₹0, taking over the original invoice."),
            ("Returned tag", "Moves to IQC (Customer Return badge) and shows Replaced by <tag>; it is checked and stocked like any other tag."),
            ("Replacement Scrap", "At L3/L4, Replacement Scrap needs Replace (pick the replacement tag) before Verify on Scrap Products."),
        ],
    },
    {
        "key": "credit_note", "group": "After sale",
        "title": "Credit Note",
        "stages": ["Return Received", "Debit Note Verified", "Verify Payment", "Payment Invoice Done", "Restock Pending", "CN Complete"],
        "detail": [
            ("Send to Credit Note", "Returns → Credit Note tab: scan the tags and enter the Debit Note Number; each tag starts at Return Received."),
            ("Move a step", "Credit Note page: move one tag or many to the next step — Debit Note Verified → Verify Payment → Payment Invoice Done → Restock Pending."),
            ("Payment Invoice Done", "The old tag is closed as Sold at ₹0, Payment Mode Credit Note."),
            ("CN Complete", "The return flag is cleared; the record is complete."),
        ],
    },
    {
        "key": "rentals", "group": "After sale",
        "title": "Rentals",
        "stages": ["Ready to Sale", "On Rent", "Ready to Sale"],
        "detail": [
            ("New Rental", "Rentals → New Rental: pick, scan or upload tags. Only Ready to Sale tags can go on rent. A RNT- record is created with customer, start date, duration and price; the tags move to On Rent."),
            ("Mark Paid", "Invoice / UTR number required."),
            ("Rental Return", "Returns → Rental Return: look up the rental, tick the tags coming back, choose Payment Due or Waive Off; the tags go back to Ready to Sale and a return receipt can be printed."),
            ("Cancel / Return all", "From the rental record: every tag goes back to Ready to Sale."),
        ],
    },
    {
        "key": "scrap", "group": "After sale",
        "title": "Scrap from L3/L4 → Scrap for Sale",
        "stages": ["L3/L4 Scrap", "L1/L2 Back to Inventory", "Tags Scrapped", "Scrap ID", "Sold"],
        "detail": [
            ("Scrap at L3/L4", "L3/L4 Repair → Scrap: Normal Scrap or Replacement Scrap, Scrap Reason required. The tag returns to L1/L2."),
            ("Back to Inventory", "L1/L2 sends the scrapped tag to Scrap Products → Scrapped Tags (grade Scrap)."),
            ("Verify", "Single or bulk Verify on Scrapped Tags puts the verified tags into one new Scrap ID on Scrap for Sale (Assigned To: nobody, no WorkID). Replacement Scrap must be Replaced first."),
            ("Sell", "Only from Scrap for Sale: set the price on the Scrap ID, then Sold / Custom Sale. Tags move to Sold and show on the Scrap Sale Report. Loose tags cannot be sold."),
        ],
    },
    # ── Spare parts ──
    {
        "key": "part_new", "group": "Spare parts",
        "title": "New Part (Parts GRN)",
        "stages": ["Parts GRN", "New crate", "Stock"],
        "detail": [
            ("Parts GRN → New", "Vendor, PO, invoice, vehicle and quantities are required; tax is worked out on the server."),
            ("Stock", "Each line's physical qty goes into the part's New crate row (created if missing)."),
            ("Price", "The line price is applied to every crate of that Part Name + Make + Model."),
        ],
    },
    {
        "key": "part_harvest", "group": "Spare parts",
        "title": "Harvest Part",
        "stages": ["Add Harvest Part / Upload Harvest", "Internal Parts GRN", "Harvest crate"],
        "detail": [
            ("Add", "Parts Manager → Add Part → Add Harvest Part, or Upload Harvest for many."),
            ("Internal GRN", "An internal Parts GRN (vendor Internal, PO Harvest) adds the qty to the part's Harvest crate row."),
            ("Price", "Lowest Parts GRN price for the same part; the typed price is used only if the part never came on a GRN."),
            ("Selling", "Harvest parts are used in repair only — they cannot be requested or sold on Part Sales."),
        ],
    },
    {
        "key": "part_request", "group": "Spare parts",
        "title": "Part Requests",
        "stages": ["Requested", "Handover / Not In Stock / Procure", "Received"],
        "detail": [
            ("Raise", "Device Profile → parts: New / Replace / Downgrade / Faulty for a tag at L1, L2 or L3, linked to the open WorkID. PNA (Part Not Available) can be marked on the tag."),
            ("Handover", "Parts Manager → Part Requests: pick the New or Harvest crate; refused if the crate has less stock."),
            ("Not In Stock / Procure", "Not In Stock closes the request; Procure opens a Sourcing Request that the Sales Manager closes."),
            ("Faulty parts", "Faulty Request tab: Scrap (listed on Scrap Products → Scrapped Parts) or Warranty Replace → Received (qty added back)."),
        ],
    },
    {
        "key": "part_consumption", "group": "Spare parts",
        "title": "Parts Consumption",
        "stages": ["Handed over", "Validate Receiving", "Received / Consumed"],
        "detail": [
            ("Validate Receiving", "On the Device Profile the engineer confirms the part arrived; status becomes Received."),
            ("Consumption", "The part shows on Parts Consumption; its cost (qty × unit price) counts in the device's P&L."),
            ("Past Final QC", "RAM / HDD spec is written to the device at once."),
        ],
    },
    {
        "key": "part_sales", "group": "Spare parts",
        "title": "Part Sales (New parts only)",
        "stages": ["Ready to Sale Parts", "Parts Sale Request", "New Parts Sale"],
        "detail": [
            ("Request", "Ready to Sale Parts lists only New parts; Request raises a Sale Request (one pending per part). A request or sale for any other part is refused."),
            ("Approve / Reject", "Parts Sale Request: Approve, or Reject with a reason. An approved request allows one sale."),
            ("Sell", "New Parts Sale: sale price and margin; the part's sold qty goes up. Listed on Spare Part Sales (export available)."),
        ],
    },
    # ── CRM & Accounts ──
    {
        "key": "accounts_kyc", "group": "CRM & Accounts",
        "title": "Account → KYC & Credit",
        "stages": ["Account added (Inactive)", "KYC verified", "Credit verified", "Active"],
        "detail": [
            ("Add account", "Accounts List → New: the account starts Inactive. Map Team sets the account team — Executive, Team Leader, Manager, AVP/VP and Finance Manager."),
            ("KYC", "Accounts → Account KYC card: Verify KYC."),
            ("Credit", "Activity Board → Account Verification: the mapped AVP/VP or Team Leader (or admin) verifies Credit and can Map Manager."),
            ("Active", "Active only when both KYC and Credit are verified; Blacklisted stays blacklisted. Every change shows in the account's History card."),
        ],
    },
    {
        "key": "supplier_deal", "group": "CRM & Accounts",
        "title": "Supplier Deal (Sourcing)",
        "stages": ["Lead Generated", "Pricing Added", "Contacted", "Inspection", "Pricing Approval", "Quote", "Negotiations", "Purchase Order", "Payment", "Stock Received", "Closed — Won / Lost"],
        "detail": [
            ("Moves on by itself", "When a stage's items are done (approvals Approved, report uploaded, PO or payment verified) the deal moves to the next stage; entering a stage starts its approvals at Pending (2026-11-11)."),
            ("Lead / Pricing", "Active Supplier / Both accounts only; Expected Close Date and From Entity on the deal. Saving the Pricing card records who priced it."),
            ("Inspection", "Assign to Inspection; the inspector uploads the Inspection Report on Activity Board → Supplier Deals."),
            ("Pricing Approval", "Level 1 on Activity Board → Pricing Approvals. Changing prices later sends it back to the same approver as Pending."),
            ("Quote / Negotiations", "Quote: document (QT-DEAL number) plus Level 1 and Level 2. Negotiations: Updated Quote plus Level 1 on Activity Board → Negotiation; a rejection sends the deal back to Pricing Approval."),
            ("Purchase Order", "Generate PO from the deal; Level 1 only (Accounts → Purchase Order card). Verify on Accounts or Issue on the PO page marks it Verified + Issued and the stage Done."),
            ("Payment", "Level 1 request + Invoice. Accounts → Supplier Payment card / page: Verify opens Complete Payment (date, amount, UTR, mode, snapshot) → stage Done; Reject needs a reason."),
            ("Stock Received", "Assign to Inventory starts the pickup (CRM → Pickup Process); the deal is linked to its Lot. Then Closed — Won, or Lost with a reason."),
        ],
    },
    {
        "key": "customer_deal", "group": "CRM & Accounts",
        "title": "Customer Deal (Buyer)",
        "stages": ["Lead Generated", "Pricing Added", "Contacted", "Screening", "Pricing Approval", "Quote", "Negotiations", "Sales Order", "Payment", "Stock Handover", "Closed — Won / Lost"],
        "detail": [
            ("Moves on by itself", "Same rule as Supplier Deals: a finished stage moves the deal on and the next stage's approvals start at Pending."),
            ("Screening", "Assign to Screening; the user uploads the Screening Report on Activity Board → Customer Deals."),
            ("Pricing Approval", "Level 1 on Activity Board → Pricing Approvals."),
            ("Quote", "Latest quote (QT-DEAL number) is the stage document. When Level 1 and Level 2 are both approved, in either order, a Sales Order is created automatically."),
            ("Negotiations", "Updated Quote plus Level 1; a rejection sends the deal back to Pricing Approval."),
            ("Sales Order", "Level 1 only (Accounts → Sales Order card) plus the customer PO file."),
            ("Payment", "Level 1 request + Invoice. Accounts → Customer Payment card / page: Verify = Complete Payment → stage Done; Reject needs a reason."),
            ("Stock Handover", "Assign to Inventory starts the pickup (Created → Scheduled → Completed → Handover)."),
            ("Close Deal", "Won / Lost can be set before Payment (2026-12-07); Close Deal ends it. Deal Info carries GTM and OEM (2026-12-09)."),
            ("ReOpen Request", "A closed deal can ask to reopen: CTO / CEO / VP / GM designations or Admin Approve or Reject on the Activity Board; Approve sends the deal back to Quote with its approvals pending, and the requester and Account Manager are notified."),
        ],
    },
    {
        "key": "quotations", "group": "CRM & Accounts",
        "title": "Deal Quotations",
        "stages": ["Added", "Negotiation", "Approved / Rejected / Expired"],
        "detail": [
            ("Create", "CRM → Quotes → New, or from a Lot; From Entity defaults to the creator's entity; number QT-DEAL-<MMYYYY><NNNN> (NNNN restarts each month); totals worked out on the server. Can be linked to a deal. Lines switch Products / Services / Solutions and pick a Line Item Master name (category copied onto the line); Model Name autofills computer specs; Ship To card; Expected Close Date (was Valid Until)."),
            ("Generate / Download", "Generate builds the PDF with the chosen terms; Download gets it."),
            ("Status", "Added → Negotiation → Approved, Rejected or Expired (beside the status badge on the quote)."),
            ("Approvals", "Quote Level 1 / Level 2 in the deal's Stage Progress; both approved (either order) creates the Sales Order."),
            ("Accounts", "Quote Records card: Completed = Approved, converted to a Sales Order or Quote Level 2 approved; other open quotes are Pending; Rejected / Expired are left out. Customer payment (UTR) and invoice are recorded on Customer Payments."),
        ],
    },
    {
        "key": "tele_quotations", "group": "CRM & Accounts",
        "title": "Telecalling Quotations",
        "stages": ["Added", "Negotiation", "Level 1 Approved / Rejected", "Download Quote"],
        "detail": [
            ("Create", "Dealers → Quotation (or Quotations → Add Quote); number QT-TELE-<MMYYYY><NNNN>; status Added. Category dropdowns, specs only for computers, Ship To card."),
            ("Payment first", "The customer pays first (2026-12-10): the quotation waits as Pending at Manager and the board shows its Payment Status."),
            ("Negotiation / Expired", "Quotations table: move Added to Negotiation, or mark Expired."),
            ("Level 1", "TeleSales Dashboard → Telecalling Quotations → Pending Approval: the creator's Report To, anyone above them in Report To, or an admin clicks Approve or Reject."),
            ("Download", "Approved quotations show 'Quote' in the Download column — a printable quotation (print / save as PDF)."),
        ],
    },
    {
        "key": "purchase_orders", "group": "CRM & Accounts",
        "title": "Purchase Orders",
        "stages": ["Draft", "Level 1 approved", "Verified + Issued", "Paid"],
        "detail": [
            ("Create", "Purchase Orders → New, or Generate PO from a Supplier Deal; From Entity on the PO."),
            ("Approval", "Level 1 only (Level 2 removed 2026-11-11): Accounts → Purchase Order card, Verify / Reject by the assigned approver."),
            ("Complete", "Verify on the Accounts page or Issue on the PO page does the same three things — PO Verified, PO Issued, the deal's Purchase Order stage Done — whichever comes first."),
            ("Payment", "The deal's Payment request is verified in Accounts (Complete Payment with UTR); the PO is marked Paid."),
        ],
    },
    {
        "key": "sales_orders", "group": "CRM & Accounts",
        "title": "Sales Orders",
        "stages": ["Quote L1 + L2 approved", "SO created", "Level 1 approved"],
        "detail": [
            ("Created", "Automatically when both Quote levels of a Customer Deal are approved (either order); header and lines copied from the quote so later quote edits never change it."),
            ("Approval", "Level 1 only (Level 2 removed 2026-11-11): Accounts → Sales Order card."),
            ("Print", "Sales Order detail page → Print / PDF."),
        ],
    },
    {
        "key": "accounts", "group": "CRM & Accounts",
        "title": "Accounts (Finance)",
        "stages": ["Pending", "Verified", "Rejected"],
        "detail": [
            ("Dashboard cards", "Account KYC, Purchase Order (Level 1), Sales Order (Level 1), Quote Records, Supplier Payment and Customer Payment. Columns: Deal ID, Supplier / Buyer, Approver, On."),
            ("Payment cards", "Pending · Verified · Rejected. Verify opens Complete Payment (date, amount, UTR, mode, snapshot): payment recorded Verified, deal's Payment stage Done. Reject asks for a reason."),
            ("Payment pages", "Supplier Payment / Customer Payment: Pending · Completed · Rejected with Verify Payment / Reject Payment and the Amount column."),
            ("Notifications", "Assignments and approvals notify the assignee, the assigner and both Report To managers in the app and by email (Master Data → Email sets the mailbox)."),
        ],
    },
    {
        "key": "pickups", "group": "CRM & Accounts",
        "title": "Pickup Process",
        "stages": ["Created", "Scheduled", "In-progress", "Completed", "In-transit", "Received / Handover"],
        "detail": [
            ("Starts", "A pickup appears when a user is assigned on a deal's Stock Received (Supplier) or Stock Handover (Customer) stage."),
            ("Supplier flow", "Created → Scheduled → In-progress → Completed → In-transit → Received."),
            ("Customer flow", "Created → Scheduled → Completed → Handover (In-progress and In-transit show Not Required)."),
            ("Move on", "CRM → Pickup Process: the assignee (or a manager) moves each pickup one step with an optional note; tiles count each step For Supplier / For Customer."),
        ],
    },
    # ── Support (2026-12-13) ──
    {
        "key": "tickets", "group": "Support",
        "title": "Support Tickets (Raise Ticket → Ticket Board)",
        "stages": ["Raised (Open)", "Pending / Hold", "Solved"],
        "detail": [
            ("Raise", "Raise Ticket in the top bar (always there, orange) or from the login page. Ticket number is 8 digits; type Issue, Feedback, Feature or Task; attachments are checked by their real file type; a ticket with no group lands in Support."),
            ("Work it", "Ticket Board (Permission Matrix: Ticket Board): categories, the conversation, properties and the requester's context. A public reply or an internal note is sent with Submit as Open, Pending, Hold or Solved; every change is in the activity log. A ticket can be converted to a task."),
            ("Requester", "Tickets Raised shows Open / Closed. Replies arrive as alerts, and the requester can answer straight from the alert."),
        ],
    },
    {
        "key": "care_agent", "group": "Support",
        "title": "Customer Care Agent (warranty & care tickets)",
        "stages": ["Sold device", "Agent paired", "Warranty shown", "Care ticket", "Resolved / Closed"],
        "detail": [
            ("Pair", "The customer installs the Care agent (Windows tray or Mac menu bar). Staff create a pairing; the agent pairs once with a short-lived code and then uses its own device-bound key (rotated), so it only ever sees its own device."),
            ("Warranty", "The agent shows a plain message: active until DD-MM-YYYY (N days left); ended — a ticket can still be raised; being set up (paired within the last 7 days); or not found — raise a ticket with “Warranty question”."),
            ("Care ticket", "Raised from the agent with a category and description; diagnostics and heartbeats help support. Statuses: open → assigned → in progress → awaiting customer / needs pickup → resolved or closed (cancelled / reopened when needed)."),
        ],
    },
]
_STAGE_WORKFLOWS_BY_KEY = {w["key"]: w for w in STAGE_WORKFLOWS}


@router.get("/stage-workflows", response_class=HTMLResponse)
async def stage_workflows_view(
    request: Request,
    current_user: User = Depends(_view),
):
    """Old Stage Workflows tab — moved into Workflow → Stage Flows (2026-11-04)."""
    return RedirectResponse("/qa/workflow?tab=stage", status_code=302)


@router.get("/stage-workflows/{workflow_key}/download")
async def stage_workflow_download(
    workflow_key: str,
    current_user: User = Depends(_view),
):
    wf = _STAGE_WORKFLOWS_BY_KEY.get(workflow_key)
    if not wf:
        raise HTTPException(404, "Workflow not found")

    lines = [wf["title"], "=" * len(wf["title"]), "", "Stages: " + " > ".join(wf["stages"]), "", "Detail:"]
    for stage_name, desc in wf["detail"]:
        lines.append(f"- {stage_name}: {desc}")
    content = "\n".join(lines) + "\n"

    from fastapi.responses import PlainTextResponse
    filename = f"workflow_{workflow_key}.txt"
    return PlainTextResponse(content, headers={
        "Content-Disposition": f'attachment; filename="{filename}"'
    })


# ── SRS Documents (Technical Spec / Functional Spec) ──────────────────────────

_TSD_CONTENT = """OXYPC INVENTORY — TECHNICAL SPECIFICATION DOCUMENT (TSD)
==========================================================
Generated from the QA Dashboard — reflects the current build.

1. SYSTEM ARCHITECTURE
-----------------------
- Backend: FastAPI (Python), async SQLAlchemy ORM
- Database: PostgreSQL (Supabase-hosted in production)
- Templating: Jinja2 server-rendered HTML, Bootstrap 5
- Deployment: Railway (project "Inventory Lifecycle", service "oxypc-inventory")
- Process model: single uvicorn worker, manual restart (no autoreload)

2. CORE MODULES
---------------
- Sourcing & GRN (Goods Receipt Note)
- IQC (Incoming Quality Check) — Product IQC, duplicate Tag/Lot review
- Stock Inward / TRC Production / Repair (L1/L2/L3) / Cosmetic / Final QC
- Overall Inventory — Tag Number, Lot Based Summary, Model Based Summary views
- Sales — Telecalling, Showroom/Counter Sale, Dispatch, Returns
- Dealer Management & Trade Partner Portal (dealer-facing PWA)
- Spare Parts — Sourcing Request, GRN, Consumption, Harvest tracking
- CRM — Contacts, Purchase Orders, Sourcing Deals, Quotations
- Admin — User Management, Master Data, Permission Matrix, Audit Log
- QA/UAT Tracking — Requirements, Test Cases, Defects, UAT, Releases, RTM

3. DATA MODEL CONVENTIONS
-------------------------
- Primary keys: uuid (or bigserial for high-volume tables)
- Soft delete: is_active flag / is_trashed flag, no physical deletes on
  serialised assets, certificates, or compliance records
- Audit: append-only audit_logs table capturing actor, before/after values,
  action, and timestamp for every state-changing operation
- Stage transitions: validated via the AllowedTransition table through
  services/control_engine.py — no manual/unvalidated stage overrides

4. SECURITY
-----------
- Session-based auth for staff (role-gated via require_module_perm),
  separate JWT-based auth for the Trade Partner dealer portal
- CSRF token verification (verify_csrf) on every state-changing POST
- RBAC enforced per-module via the Permission Matrix (admin-configurable)
- Passwords hashed (never stored in plaintext); portal login credentials
  are per-dealer and independently resettable by an admin

5. INTEGRATIONS
---------------
- WhatsApp messaging (per-user session, multi-client)
- Railway CLI for production database operations (audited, approval-gated)

6. NON-FUNCTIONAL REQUIREMENTS
-------------------------------
- No client-side pagination on core reports — server-computed lists
- DataTable sorting/pagination on high-volume list screens
- Regression sweep (_scan_routes.py) run before every commit — validates
  every parameter-free GET route returns a non-error response

This document is generated on demand from the QA Dashboard and reflects the
live module list as of the current codebase — regenerate after any major
architectural change.
"""

_FSD_CONTENT = """OXYPC INVENTORY — FUNCTIONAL SPECIFICATION DOCUMENT (FSD)
===========================================================
Generated from the QA Dashboard — reflects the current build.

1. PURPOSE
----------
OxyPC Inventory Lifecycle is the operational ERP for OxyPC Computers' IT asset
refurbishment lifecycle — from sourcing/GRN through IQC, repair, cosmetic
and final QC, into inventory, and out through sales/dispatch or the dealer
trade partner portal.

2. USER ROLES
-------------
- Admin — full system access, dashboards, master data, permissions
- Inventory Manager — stock movement, bucket allocation, lot management
- IQC / QC staff — incoming inspection, grading, stage moves
- Repair (L1/L2/L3) staff — device repair workflow
- Telecaller — outbound dealer calling, quotations, telecalling sales
- Sales / Counter Sale Executive — showroom sales, dispatch
- Dealer (Trade Partner portal) — token booking, browsing floors, own orders

3. KEY WORKFLOWS
-----------------
a. Sourcing > GRN
   Vendor/lot sourced -> GRN raised -> devices registered against the lot.
b. GRN > IQC
   GRN'd devices enter Incoming Quality Check; grade, device type, and
   duplicate Tag/Lot conflicts are resolved before entering the pipeline.
c. IQC > Stock IN > Repair > Cosmetic > Final QC > Ready To Sale
   Devices move through validated stage transitions only (AllowedTransition
   rules); every move is logged with actor + timestamp.
d. Ready to Sale > Sold
   Devices are sold via Telecalling, Showroom/Counter Sale, or Procurement
   channel; sale price, buyer, and channel are recorded.
e. Sold > Return
   Returned devices re-enter the pipeline with return_status and replaced
   flags tracked for warranty/audit purposes.

4. REPORTING & DASHBOARDS
--------------------------
- Admin Dashboard — 12+ stat cards (Products, Stage Products, GRN, Parts,
  Dealers, Accounts, PO, Source Requests, In/Out, Sales) + 5 chart groups
  (weekly product/parts movement, stage distribution, sourcing/sales price)
- QA Dashboard — Requirements, Test Cases, Defects, UAT Board, Releases,
  RTM, Stage Workflows, SRS Documents
- Trade Partner Portal — dealer-facing floors, token booking, order history

5. ACCEPTANCE CRITERIA (SAMPLE)
--------------------------------
- A device cannot move to a stage not explicitly allowed from its current
  stage (enforced server-side, not just in the UI).
- Every stage move, sale, and return writes an audit_logs entry.
- Dealer portal login only works for dealers with portal_enabled = true
  and a registered portal_phone.
- Admin Dashboard card totals reconcile against a direct DB count query.

This document is generated on demand from the QA Dashboard and reflects the
live workflow list as of the current codebase — regenerate after any major
process change.
"""


@router.get("/srs/technical-spec/download")
async def srs_technical_spec_download(current_user: User = Depends(_view)):
    from fastapi.responses import Response
    from utils.srs_pdf import build_spec_pdf
    pdf_bytes = build_spec_pdf(
        doc_code="TSD-1.0",
        title=_wl.text("OxyPC Inventory Lifecycle — Technical Specification Document"),
        subtitle="Architecture, data model, security, and integrations",
        raw_content=_TSD_CONTENT,
        generated_on=app_now().strftime("%d %b %Y"),
    )
    return Response(pdf_bytes, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{_wl.file_tag()}_Technical_Specification_Document.pdf"'
    })


@router.get("/srs/functional-spec/download")
async def srs_functional_spec_download(current_user: User = Depends(_view)):
    from fastapi.responses import Response
    from utils.srs_pdf import build_spec_pdf
    pdf_bytes = build_spec_pdf(
        doc_code="FSD-1.0",
        title=_wl.text("OxyPC Inventory Lifecycle — Functional Specification Document"),
        subtitle="Roles, workflows, and acceptance criteria",
        raw_content=_FSD_CONTENT,
        generated_on=app_now().strftime("%d %b %Y"),
    )
    return Response(pdf_bytes, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{_wl.file_tag()}_Functional_Specification_Document.pdf"'
    })


# Design System PDF: now document 07 of the Product Handbook (2026-11-06; its
# own /srs/design-system/download route was removed).


# Product Handbook (2026-11-04; set replaced 2026-11-06, Pankaj) — 7 documents
# plus the combined handbook, fixed PDFs in qa_docs/handbook/. 2026-12-13: each
# document gained "Update — 13 Dec 2026" pages (qa_docs/handbook_updates/build.py)
# and the Design System is v2.8.
# (key, file, title, description, pages)
SRS_HANDBOOK = [
    ("handbook", "00_OxyPC_Handbook_All_Documents.pdf", "Complete Handbook", "All 7 documents in one file · updated 13 Dec 2026", 258),
    ("product-overview", "01_Product_Overview.pdf", "Product Overview", "Key findings, vision, roadmap and KPI definitions", 25),
    ("brd", "02_Business_Requirements_BRD.pdf", "Business Requirements (BRD)", "Objectives, scope, requirements, risks; business rules & SOPs", 31),
    ("personas", "03_Personas_and_Journeys.pdf", "Personas & Journeys", "The 12 roles, their journeys, and how a device moves through every stage", 35),
    ("permission-security", "04_Permission_and_Security_Rules.pdf", "Permission & Security Rules", "Who can see and do what, and how the app protects its data", 33),
    ("technical-architecture", "05_Technical_Architecture.pdf", "Technical Architecture", "System design, data model, integrations and decisions", 63),
    ("uat-dr", "06_UAT_and_Disaster_Recovery.pdf", "UAT & Disaster Recovery", "Test and sign-off, recovery runbook, deployment", 36),
    ("design-system", "07_Design_System_v2.8.pdf", "Design System v2.8", "Colours, type, layout, components, menus, motion and their rules", 33),
]
_SRS_HANDBOOK_BY_KEY = {k: f for k, f, *_ in SRS_HANDBOOK}


@router.get("/srs/handbook/{doc_key}/download")
async def srs_handbook_download(doc_key: str, current_user: User = Depends(_view)):
    import os
    from fastapi.responses import FileResponse
    fname = _SRS_HANDBOOK_BY_KEY.get(doc_key)
    if not fname:
        raise HTTPException(status_code=404, detail="Document not found")
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "qa_docs", "handbook", fname)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Document not found")
    return FileResponse(path, media_type="application/pdf", filename=_wl.file_tag() + "_" + fname[3:].replace("OxyPC_", ""))


# Module & Interconnectivity Map downloads removed 2026-11-06 (not in the
# updated document set). utils/module_map_doc.py is no longer called.
