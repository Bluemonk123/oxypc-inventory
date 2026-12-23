import csv
import io
from templates_config import templates
from fastapi import APIRouter, Depends, Form, Request, HTTPException, File, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, StreamingResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete, update, func
from database import get_db
from models.user import User, UserRole
from models.master import MasterData
from models.role_permissions import (
    RoleModulePermission, CustomRole, RoleAdditionalPermission,
    get_cached_perms, set_cached_perms, _PERM_CACHE,
    set_cached_additional_perms, _ADDITIONAL_PERM_CACHE,
    get_cached_module_hidden, set_cached_module_hidden, _MODULE_HIDDEN_CACHE,
    DEFAULT_DISABLED_MODULES,
)
from models.settings import AppSetting
from auth.dependencies import require_module_perm, get_current_user, require_roles, verify_csrf
from routers.admin import _role_data
from utils.master_data import refresh_master_cache
from utils.size_units import space_size_unit, MASTER_SIZE_CATEGORIES

router = APIRouter(prefix="/admin/master", tags=["master"], dependencies=[Depends(verify_csrf)])
admin_only = require_roles(UserRole.admin)


async def real_admin(current_user: User = Depends(get_current_user)) -> User:
    """Admin role only (2026-12-23, Pankaj). admin_only also lets in a role with
    Master Data ticked in the matrix (sub_admin); that role may manage the
    dropdown lists, never permissions, roles, 2-Step Login, visibility or email."""
    if current_user.role != UserRole.admin:
        raise HTTPException(status_code=403, detail="Only an admin can change this")
    return current_user

# ── Accordion groupings for Tab 1 (Dropdown Configuration) ──────────────────
ACCORDION_SECTIONS = [
    {
        "id": "device", "label": "Device & Laptop", "icon": "bi-laptop",
        "cat_keys": [
            "entity", "brand", "sub_category", "device_type", "processor_brand", "processor_series",
            "generation", "storage_type", "storage_size", "ram_type", "ram_size", "screen_size", "grade",
            "battery_health", "os_version", "color", "port_type", "cosmetic_issue", "cosmetic_grade",
        ],
    },
    {
        "id": "repair", "label": "Repair & QC", "icon": "bi-tools",
        "cat_keys": [
            # The three parts lists sit together at the top of the section —
            # they are edited as a set (brand + name + category) whenever the
            # store adds a part, so splitting them across the accordion meant
            # scrolling past a dozen repair-issue lists between each edit.
            "spare_part_brand", "part_category", "iqc_part_category",
            "l34_activity", "l1_issue", "l2_issue", "l3_issue", "repair_issue",
            "repair_resolution", "qc_check_item",
            "repair_action_taken", "repair_received_from", "repair_scrap_reason",
            "repair_source_type", "qc_failure_reason", "cosmetic_final_qc_status",
            "iqc_r2v3_grade_category",
        ],
    },
    {
        "id": "inventory", "label": "Inventory & Logistics", "icon": "bi-box-seam",
        "cat_keys": [
            "floor", "warehouse", "location_zone", "location_unit_type", "supplier",
            "data_destruction_method",
            "transfer_type", "po_category", "spare_parts_ram_action", "spare_parts_ram_gb",
            "spare_parts_consume_stage", "report_year", "holiday",
        ],
    },
    {
        "id": "sales", "label": "Sales & Returns", "icon": "bi-receipt",
        "cat_keys": [
            "payment_mode", "transport_mode", "delivery_courier", "return_reason", "condition_on_return",
            "customer_state", "sale_warranty_type", "return_type",
            "product_return_reason", "dealer_credit_reason",
        ],
    },
    {
        "id": "telecalling", "label": "Telecalling", "icon": "bi-telephone",
        "cat_keys": [
            "tc_category", "tc_model", "tc_configuration",
            "tc_deal_status", "tc_whom_to_sell", "tc_deals_in", "tc_stock_type",
        ],
    },
    {
        "id": "assign_leads", "label": "Assign Social Leads", "icon": "bi-person-lines-fill",
        "cat_keys": ["asl_status"],
    },
    {
        "id": "dealers", "label": "Dealer Management", "icon": "bi-people",
        "cat_keys": [
            "dealer_dealer_type", "dealer_sub_category", "dealer_state", "india_zone", "dealer_status",
            "call_outcome", "call_mode", "call_type",
        ],
    },
    {
        "id": "crm", "label": "CRM", "icon": "bi-diagram-3",
        "cat_keys": [
            "crm_source_type", "crm_material_type", "crm_buyer_type",
            "crm_priority", "crm_activity_type", "crm_activity_outcome", "crm_credit_days",
            "crm_gtm", "service_category", "solution_category",   # 2026-12-09: Deal GTM, Line Item Master
        ],
    },
    {
        "id": "other_modules", "label": "WhatsApp / Market / Attendance / QA", "icon": "bi-grid-3x3-gap",
        "cat_keys": [
            "whatsapp_message_type", "whatsapp_group_category",
            "market_trade_type", "market_item_category", "market_condition",
            "attendance_status", "qa_environment", "ticket_group",
        ],
    },
    # Product Model Names (2026-11-06, Pankaj): one place for every model name,
    # filled from the tags by "Reload". Shown full width, values in 1-4 columns.
    {
        "id": "product_models", "label": "Product Model Names", "icon": "bi-type",
        "cat_keys": ["product_model_name"], "wide": True,
    },
]

# ── Module list for Tab 2 (Permission Matrix) ─────────────────────────────────
# Keys MUST match the has_perm(role, '<key>', ...) checks used in templates/base.html
# so that enabling/disabling here actually shows/hides the nav item.
PERM_MODULES = [
    # ── Top-level ──────────────────────────────────────────────────
    ("dashboard",            "Admin Dashboard"),
    ("dispatch",             "TRC Dashboard"),
    ("inventory_requests",   "Inventory Request"),
    ("model_requested",      "Model Requested"),
    ("devices",              "Inventory Search"),
    ("activity_board",       "Activity Board"),       # 2026-11-06: Supplier / Customer Deals + Account Verification
    # ── ATTENDANCE ─────────────────────────────────────────────────
    ("attendance",           "My Attendance"),
    ("attendance_report",    "Attendance Report"),
    # ── INTAKE ─────────────────────────────────────────────────────
    ("grn",                  "GRN with Invoice"),
    ("lots",                 "Lot Overview"),
    ("iqc",                  "IQC Line Items"),
    ("grn_post_iqc",         "GRN post IQC"),
    ("grn_records",          "GRN Records"),
    ("entity_movement",      "Entity Movement"),
    # ── INVENTORY ──────────────────────────────────────────────────
    ("stock",                "Stock Inwards"),
    ("production_manager",   "Production Manager"),
    ("extended_warranty",    "Extended Warranty"),
    ("part_estimation",      "Part Estimation"),
    ("rentals",              "Rentals"),
    ("credit_note",          "Credit Note"),
    ("scrap_products",       "Scrap Products"),
    ("transfers",            "Move Device"),
    ("line_item_master",     "Line Item Master"),    # OFF by default (DEFAULT_DISABLED_MODULES), 2026-12-09
    # ── REPAIR ─────────────────────────────────────────────────────
    ("repair_l1",            "L1 Repair"),
    ("repair_l2",            "L2 Repair"),
    ("repair_l3",            "L3 Repair"),
    # repair_l3 above is still the permission key gating the sidebar's L3/L4
    # link (has_perm(role,'repair_l3','enable')) — this entry is the label
    # key that link's sidebar_label() call actually reads, which had no
    # PERM_MODULES row at all, so it could never be renamed from Sidebar
    # Config or shown on Module Page Titles.
    ("repair_l3l4",          "L3/L4 Repair"),
    ("qc_check",             "Stress Test"),
    # ── COSMETIC REFURB ────────────────────────────────────────────
    # Split from a single "cosmetic" key into one per pipeline page so each
    # can be enabled/edited independently (routers/cosmetic.py
    # PERM_MODULE_BY_STAGE / ASSIGN_ON_MOVE_STAGES).
    ("cosmetic_received",     "Cosmetic Received"),
    ("cosmetic_cleaning",     "Cosmetic - Cleaning"),
    ("cosmetic_putty",        "Cosmetic - Putty"),
    ("cosmetic_dry_sanding",  "Cosmetic - Dry Sanding"),
    ("cosmetic_masking",      "Cosmetic - Masking"),
    ("cosmetic_painting",     "Cosmetic - Painting"),
    ("cosmetic_water_sanding","Cosmetic - Water Sanding"),
    ("cosmetic_completed",    "Cosmetic Completed"),
    ("cosmetic_finalqc",     "Final QC"),
    ("rma_devices",          "RMA Devices"),         # OFF by default (DEFAULT_DISABLED_MODULES), 2026-11-27
    ("pre_sale_iqc",         "Pre-Sale QC"),         # OFF by default (DEFAULT_DISABLED_MODULES), 2026-10-29
    ("workid_status",        "WorkID Status"),
    # ── STORE MANAGER ──────────────────────────────────────────────
    ("parts_dashboard",      "Parts Dashboard"),
    ("spare_parts",          "Parts Manager"),
    ("parts_sale_request",   "Parts Sale Request"),
    ("spare_parts_purchase", "Parts GRN / Parts Purchased"),  # 2026-10-30: one key gates both /parts-grn and /spare-parts/purchase
    ("parts_tracking",       "Parts Tracking"),
    ("parts_consumption",    "Parts Consumption"),
    # ── CRM ────────────────────────────────────────────────────────
    ("crm_dashboard",        "CRM Dashboard"),
    ("crm_contacts",         "Contact Leads"),
    ("crm_sourcing",         "Sourcing Deals"),
    ("crm_sales_opp",        "Sales Opportunities"),
    ("crm_price_matrix",     "Price Matrix"),
    # Gated on crm_sales_opp in the sidebar (quotes hang off Buyer Deals and
    # share their access) rather than its own permission — this entry exists
    # purely so Sidebar Config / Module Page Titles have a row for its label.
    ("crm_quotes",           "Quotes"),
    ("crm_purchase_orders",  "Purchase Orders"),
    ("crm_pickups",          "Pickup Process"),        # 2026-11-11, default disabled
    ("crm_analytics",        "CRM Analytics"),
    ("crm_assign_leads",     "Assign Social Leads"),
    # ── EXTERNAL PARTNER ──────────────────────────────────────────────
    # Split from a single "trade_partner" key into one per portal-admin page
    # (2026-09-22), same convention as the earlier cosmetic-pipeline split,
    # so each can be enabled per role independently. All 8 default disabled
    # for every role — see migrate_seed_trade_partner_split_perms.py.
    ("trade_partner_partners",    "External Partner - Partner Accounts"),
    ("trade_partner_listings",    "External Partner - Listings Manager"),
    ("trade_partner_bookings",    "External Partner - Bookings Queue"),
    ("trade_partner_my_desk",     "External Partner - My Desk"),
    ("trade_partner_floors",      "External Partner - Margin Floors"),
    ("trade_partner_settings",    "External Partner - Portal Settings"),
    ("trade_partner_manage_lots", "External Partner - Manage Lots"),
    ("trade_partner_all_deals",   "External Partner - All Deals"),
    ("trade_partner_bids",        "External Partner - Bids Created"),
    # ── CUSTOMER CARE AGENT ──────────────────────────────────────────
    ("care_support",         "Customer Care"),
    # ── SALES & CRM ────────────────────────────────────────────────
    ("telesales_dashboard",  "TeleSales Dashboard"),
    ("block_tags",           "Block Tags"),
    ("sales",                "Ready to Sale"),
    ("sales_list",           "Sales List"),
    ("ready_to_sale_parts",  "Ready to Sale Parts"),
    ("scrap_for_sale",       "Scrap for Sale"),
    ("scrap_sale_report",    "Scrap Sale Report"),   # OFF by default (DEFAULT_DISABLED_MODULES)
    ("part_sales",           "Spare Part Sales"),
    ("gate_pass",            "Gate Pass"),
    ("partner_payments",     "Partner Payments"),
    ("returns",              "Returns"),
    ("dealers",              "Dealers"),
    ("telecaller_leads",     "Telecaller Lead"),     # OFF by default (DEFAULT_DISABLED_MODULES), 2026-12-09
    ("telecaller_end_users", "Telecaller End Users"), # OFF by default (DEFAULT_DISABLED_MODULES), 2026-12-11
    ("telecalling",          "Telecalling"),
    ("quotations",           "Quotations"),
    ("model_requests",       "Model Requests"),
    ("whatsapp",             "WhatsApp"),
    ("sales_coordinator",    "Sales Coordinator"),   # OFF by default (DEFAULT_DISABLED_MODULES), 2026-11-14
    ("assign_dealer_leads",  "Assign Dealer Leads"),
    # ── FINANCE ────────────────────────────────────────────────────
    ("finance",              "Accounts"),
    ("finance_supplier",     "Supplier Payments"),
    ("finance_customer",     "Customer Receipts"),
    ("physical_audits",      "Physical Audits"),
    # ── INVENTORY LOCATIONS ────────────────────────────────────────
    ("locations",            "Location Map"),
    ("location_gaps",        "Gap Alerts"),
    ("location_audit",       "Zone Audit"),
    ("location_master",      "Manage Locations"),
    ("location_trash",       "Trash"),
    # ── REPORTS ────────────────────────────────────────────────────
    ("reports",              "Lot P&L"),
    ("report_sales",         "Sales Report"),
    ("report_daily_stock",   "Daily Stock"),
    ("report_stage",         "Stage Log"),
    ("report_bizpl",         "Business P&L"),
    ("report_aging",         "Stock Aging"),
    ("report_overdue",       "Overdue Devices"),
    ("report_receivables",   "Receivables"),
    ("market",               "Market Intel"),
    # ── ADMIN (admin-only) ────────────────────────────────────────────────
    # Product Management (2026-11-05): one row per page; the sidebar group
    # shows when any of them is enabled.
    ("qa",                   "QA Dashboard"),
    ("qa_uat",               "UAT Analysis"),
    ("qa_ux",                "UX Journeys"),
    ("ticket_board",         "Ticket Board"),          # 2026-11-13: helpdesk for raised tickets
    ("manuals",              "Manuals"),
    ("software_terms",       "Software Terms"),        # 2026-11-29: view = all; add/edit/delete need this ticked
    # ── APPLICATION SETTINGS (admin-only by default; grantable via matrix) ─
    ("move_device_internal", "Move Device Internal"),
    ("stage_control",        "Stage Control"),
    ("aging_tracker",        "Aging Tracker"),
    ("stage_audit_log",      "Stage Audit Log"),
    ("system_audit_log",     "System Audit Log"),
    ("wa_audit_log",         "WA Audit Log"),
    # ── ADMIN SETTINGS accordion (admin-only by default; grantable to
    #    sub_admin — or any role — via this matrix / the Sub Admin Role tab) ─
    ("admin_users",          "Users"),
    ("admin_master",         "Master Data"),
    # Extra Settings (2026-11-16, Pankaj): System Colors, Email, Sidebar
    # Config, Sidebar Alignment, Page Title Config — replaces the separate
    # Sidebar Config / Module Page Titles rows. OFF by default (admin only).
    ("extra_settings",       "Extra Settings"),
    ("company_settings",     "Company Settings"),
    ("cost_config",          "Cost Config"),
    ("attendance_config",    "Attendance Config"),
    ("terms_conditions",     "Terms & Conditions"),
    # ── PRODUCT MASTER (2026-10-14) — OFF by default for every role
    #    (models.role_permissions.DEFAULT_DISABLED_MODULES) ─────────────
    ("pm_product_master",    "Product Master"),
    ("pm_pricing_calculator", "Pricing Calculator"),
    ("pm_hardware",          "Hardware"),
    ("pm_spare_parts",       "Spare Parts"),
    ("pm_product_pricing",   "Product Pricing"),
]

# ── Permission Matrix module names (2026-11-03): "<Sidebar section> - <Sidebar
# name>", e.g. "Intake - Lot Overview". The section comes from where the
# module's link sits in templates/base.html; the name is its CURRENT sidebar
# label (Sidebar Config), so renaming a sidebar item renames it here too.
# Modules with no sidebar link of their own borrow the section of the page
# they live on; links above the first section show the name alone.
_SECTION_FROM = {
    "repair_l2": "repair_l1", "repair_l3": "repair_l1",
    "cosmetic_cleaning": "cosmetic_received", "cosmetic_putty": "cosmetic_received",
    "cosmetic_dry_sanding": "cosmetic_received", "cosmetic_masking": "cosmetic_received",
    "cosmetic_painting": "cosmetic_received", "cosmetic_water_sanding": "cosmetic_received",
    "cosmetic_completed": "cosmetic_received", "company_settings": "admin_users",
}
_KEEP_UPPER = {"CRM", "QC", "IQC", "TRC", "GRN", "P&L", "WA", "QA", "PNA"}
_SIDEBAR_SECTIONS_CACHE: dict | None = None
_SIDEBAR_ORDER: dict = {}


def _section_title(sec: str) -> str:
    return " ".join(w if w.upper() in _KEEP_UPPER else w.capitalize() for w in (sec or "").split())


def _sidebar_sections() -> dict:
    """{module_key: (section or None, default sidebar label)} parsed from base.html."""
    global _SIDEBAR_SECTIONS_CACHE
    if _SIDEBAR_SECTIONS_CACHE is None:
        import os
        import re
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates", "base.html")
        out, sec = {}, None
        try:
            for line in open(path, encoding="utf-8"):
                m = re.search(r'<li class="nav-section"[^>]*>([^<]+)</li>', line)
                if m:
                    sec = m.group(1).strip()
                for k, d in re.findall(r"sidebar_label\('([a-z0-9_]+)',\s*'([^']*)'\)", line):
                    if k not in out:
                        _SIDEBAR_ORDER[k] = len(_SIDEBAR_ORDER)   # position in the sidebar
                    out.setdefault(k, (sec, d))
        except OSError:
            pass
        _SIDEBAR_SECTIONS_CACHE = out
    return _SIDEBAR_SECTIONS_CACHE


def perm_modules_in_sidebar_order() -> list:
    """PERM_MODULES sorted the way the sidebar lists them (2026-11-03), so a
    section's items sit together in the matrix. A module with no sidebar link
    of its own sits right after the page it lives on (_SECTION_FROM); any
    other comes last, in its PERM_MODULES order."""
    _sidebar_sections()
    # Follows Extra Settings → Sidebar Alignment when an order is saved
    # (2026-11-16); base.html order otherwise.
    try:
        from services.sidebar_layout import effective_ranks
        order = effective_ranks() or _SIDEBAR_ORDER
    except Exception:
        order = _SIDEBAR_ORDER
    big = max(order.values(), default=0) + 1

    def pos(item):
        i, (key, _label) = item
        if key in order:
            return (order[key], 0, i)
        host = _SECTION_FROM.get(key)
        if host in order:
            return (order[host], 1, i)
        return (big, 0, i)
    return [m for _i, m in sorted(enumerate(PERM_MODULES), key=pos)]


def perm_module_display_names() -> dict:
    """{module_key: "Section - Current sidebar name"} for the Permission Matrix."""
    from models.role_permissions import get_cached_sidebar_label
    sb = _sidebar_sections()
    names = {}
    for key, label in PERM_MODULES:
        sec, default = sb.get(key, (None, None))
        if key not in sb and key in _SECTION_FROM:
            sec = sb.get(_SECTION_FROM[key], (None, None))[0]
        name = get_cached_sidebar_label(key, default or label)
        sec_t = _section_title(sec) if sec else ""
        names[key] = f"{sec_t} - {name}" if sec_t and not name.lower().startswith(sec_t.lower()) else name
    return names


# ── Sub Admin Role tab (item 7) ───────────────────────────────────────────────
# 'admin_settings' is a SYNTHETIC master switch — not a real navigable page, so
# it stays out of PERM_MODULES (would render nonsensically on the Sidebar
# Config / Module Page Titles pages, which iterate PERM_MODULES expecting real
# URLs). It's the one thing exclusive to the "Sub Admin Role" tab; every other
# admin module above is a real page and lives in PERM_MODULES so it shows
# consistently in the general Permission Matrix, Sidebar Config, and Module
# Page Titles too — any role can be granted it there, not just sub_admin.
SUB_ADMIN_EXTRA_MODULES = [
    ("admin_settings",    "Admin Settings (accordion master switch)"),
]

# Everything the Sub Admin Role tab can toggle for the sub_admin role: every
# regular module PLUS the synthetic master switch above.
SUB_ADMIN_MODULES = PERM_MODULES + SUB_ADMIN_EXTRA_MODULES
SUB_ADMIN_ROLE = "sub_admin"

# ── Global Visibility tab ─────────────────────────────────────────────────────
# Same module list as Sub Admin Role (includes the synthetic 'admin_settings'
# switch, since hiding the whole Admin Settings accordion is a real, useful
# toggle) MINUS 'admin_master' — Master Data is the page this very tab lives
# on, so hiding it would strand admin with no UI path left to undo the hide.
# Unlike has_perm()/has_explicit_perm() (role-scoped, admin always bypasses),
# this hides a module from EVERY user including admin — see
# models/role_permissions.py get_cached_module_hidden / module_hidden() in
# templates_config.py.
GLOBAL_VISIBILITY_MODULES = [(k, l) for k, l in SUB_ADMIN_MODULES if k != "admin_master"]
# OxyPC Assistant on/off for everyone (2026-12-08, Pankaj): hides the top bar icon and the
# floating button, and the assistant stops answering (routers/assistant.py).
GLOBAL_VISIBILITY_MODULES.append(("assistant", "OxyPC Assistant (Chatbot)"))
# …and where it shows (2026-12-08, Pankaj): sub switches under it
GLOBAL_VISIBILITY_MODULES.append(("assistant_topbar", "Top Bar icon"))
GLOBAL_VISIBILITY_MODULES.append(("assistant_floating", "Floating button (bottom right)"))
GLOBAL_HIDDEN_PREFIX = "global_hidden_"


async def load_module_visibility_to_cache(db: AsyncSession) -> None:
    """Populate the in-memory Global Visibility cache from AppSetting rows.
    Called at app startup and after every toggle. Missing rows default to
    visible (not hidden) via get_cached_module_hidden()."""
    rows = (await db.execute(
        select(AppSetting).where(AppSetting.key.like(f"{GLOBAL_HIDDEN_PREFIX}%"))
    )).scalars().all()
    _MODULE_HIDDEN_CACHE.clear()
    for r in rows:
        module_key = r.key[len(GLOBAL_HIDDEN_PREFIX):]
        _MODULE_HIDDEN_CACHE[module_key] = (r.value == "1")

PERM_ACTIONS = [
    ("can_enable", "Enable"),
    ("can_dashboard", "Dashboard View"),      # Option C dashboard on the page (2026-11-14, services/dash_access.py)
    ("can_pricing", "Pricing View"),          # see prices (was "Pricing")
    ("can_pricing_add", "Pricing Add"),       # set / change prices (2026-11-03)
    ("can_pricing_export", "Pricing Export"), # price columns in exports (2026-11-03)
    ("can_add", "Add"),
    ("can_edit", "Edit"),
    ("can_delete", "Delete"),
    ("can_upload", "Upload"),
    ("can_export", "Export"),
]


def module_action_map() -> dict:
    """{module: {"add", "edit", ...}} — which action ticks actually gate
    something for each module, from auth/route_actions.py. Ticks a module has
    no route for show as "—" in the matrix. Pricing is always offered: it
    also hides price columns on the module's pages, not only price changes."""
    from auth.route_actions import ROUTE_ACTIONS
    out: dict = {}
    for entry in ROUTE_ACTIONS.values():
        if not entry:
            continue
        mods, action = entry
        for m in ((mods,) if isinstance(mods, str) else mods):
            out.setdefault(m, set()).update(action if isinstance(action, tuple) else (action,))
    from services.dash_access import DASH_MODULES   # Dashboard View only where a page has a dashboard
    for m in DASH_MODULES:
        out.setdefault(m, set()).add("dashboard")
    return out

# ── Role Additional Permissions — cross-cutting, not tied to any one module ──
# "Add New Data" was split into per-record-type toggles (can_add_lot/iqc/grn)
# so an admin can grant "raise a lot" without also granting "register an IQC
# device" — the old single switch couldn't distinguish those. The Edit group
# is new: unlike the per-module matrix's Edit checkbox (display-only — see
# has_perm()'s docstring), these ARE enforced (require_additional_perm).
ADDITIONAL_PERMS = [
    ("can_upload",        "File Upload"),
    ("can_download",      "File Download"),
    ("can_export",        "File Export"),
    ("can_print",         "Print Page"),
    ("can_add_lot",       "Add Lot"),
    ("can_add_iqc",       "Add IQC"),
    ("can_add_grn",       "Add GRN"),
    ("can_edit_devices",  "Devices Edit"),
    ("can_edit_iqc",      "IQC Edit"),
    ("can_edit_lot",      "Lot Edit"),
    ("can_edit_grn",      "GRN Edit"),
]

CATEGORIES = [
    # ── Device Identity ───────────────────────────────────────────
    ("entity",              "Entities",                     "laptop"),
    ("brand",               "Device Brands",                "laptop"),
    ("sub_category",        "Device Sub-Categories",        "laptop"),
    ("device_type",         "Device Form Factors",          "laptop"),
    ("processor_brand",     "CPU Brands",                   "laptop"),
    ("processor_series",    "CPU Processor",                "laptop"),
    ("generation",          "CPU Generation",               "laptop"),
    ("storage_type",        "Storage Types",                "laptop"),
    ("storage_size",        "Storage Sizes",                "laptop"),
    ("ram_type",            "RAM Types",                    "laptop"),
    ("ram_size",            "RAM Sizes",                    "laptop"),
    ("screen_size",         "Screen Sizes",                 "laptop"),
    ("grade",               "Device Grades",                "laptop"),
    ("battery_health",      "Battery Health Levels",        "laptop"),
    ("os_version",          "OS Versions",                  "laptop"),
    ("color",               "Colors",                       "laptop"),
    ("port_type",           "Port Types",                   "laptop"),
    ("cosmetic_issue",      "Cosmetic Issues",              "laptop"),
    ("cosmetic_grade",      "Cosmetic Grade Descriptions",  "laptop"),
    # ── Repair ───────────────────────────────────────────────────
    ("l34_activity",        "L3/L4 Mark Complete Activities","repair"),
    ("l1_issue",            "L1 Repair Issues",             "repair"),
    ("l2_issue",            "L2 Repair Issues",             "repair"),
    ("l3_issue",            "L3 Repair Issues",             "repair"),
    ("repair_issue",        "General Repair Issues",        "repair"),
    ("repair_resolution",   "Repair Resolutions",           "repair"),
    ("spare_part_brand",    "Spare Part Brands",            "repair"),
    ("part_category",       "Spare Part Names",             "repair"),
    ("qc_check_item",       "QC Check Items",               "repair"),
    ("repair_action_taken", "Repair L3: Action Taken",      "repair"),
    ("repair_received_from","Repair L3: Received From",     "repair"),
    ("repair_scrap_reason", "Repair L3: Scrap Reason",      "repair"),
    ("repair_source_type",  "Repair L3: Customer/Internal", "repair"),
    ("qc_failure_reason",   "Cosmetic/QC: Failure Reason",  "repair"),
    ("cosmetic_final_qc_status", "Cosmetic: Final QC Status", "repair"),
    ("iqc_r2v3_grade_category", "IQC: R2V3 Grade Category",  "repair"),
    ("iqc_part_category",   "Parts: Part Category",         "repair"),
    # ── Inventory / Logistics ─────────────────────────────────────
    ("floor",               "Floors / Locations",           "inventory"),
    ("warehouse",           "Warehouses",                   "inventory"),
    ("location_zone",       "Storage Locations: Zone",      "inventory"),
    ("location_unit_type",  "Storage Locations: Unit Type", "inventory"),
    ("supplier",            "Suppliers",                    "inventory"),
    ("data_destruction_method", "Data Destruction Methods", "inventory"),
    ("transfer_type",       "Transfers: Transfer Type",     "inventory"),
    ("po_category",         "Purchase Orders: PO Category", "inventory"),
    ("spare_parts_ram_action", "Spare Parts: RAM Action",    "inventory"),
    ("spare_parts_ram_gb",  "Spare Parts: RAM Capacity (GB)", "inventory"),
    ("spare_parts_consume_stage", "Spare Parts: Consumption Stage", "inventory"),
    ("report_year",         "Reports: Year Options (Dashboard/Business P&L)", "inventory"),
    # Holidays (2026-11-18, Pankaj): left out of the All Inventories export's
    # Ageing days, like Sundays. Value = the date (26-Jan-2026 or 2026-01-26), Description = its name.
    ("holiday",             "Ageing: Holidays (Value = date e.g. 26-Jan-2026, Description = name)", "inventory"),
    # ── Sales / Returns ──────────────────────────────────────────
    ("payment_mode",        "Payment Modes",                "sales"),
    ("transport_mode",      "Sales: Transport Mode",        "sales"),
    ("delivery_courier",    "Sales: Delivery Courier",      "sales"),
    ("return_reason",       "Return Reasons",               "sales"),
    ("condition_on_return", "Condition on Return",          "sales"),
    ("customer_state",      "Sales: Customer State (GST)",  "sales"),
    ("sale_warranty_type",  "Sales: Warranty Type",         "sales"),
    ("return_type",         "Sales: Return Type",           "sales"),
    ("product_return_reason", "Sales: Product Return Reason", "sales"),
    ("dealer_credit_reason", "Dealers: Credit Note Reason", "sales"),
    # ── Dealer Management ─────────────────────────────────────────
    ("dealer_dealer_type",  "Dealers: Dealer Type",         "dealers"),
    ("dealer_sub_category", "Dealers: Dealer Sub Category", "dealers"),
    ("dealer_state",        "Dealers: State",               "dealers"),
    ("india_zone",          "Dealers: India Zones (State → Zone)", "dealers"),   # 2026-12-08: Dealer Management India Zone column / filter
    ("dealer_status",       "Dealers: Status",              "dealers"),
    ("call_outcome",        "Dealer Calls: Call Outcome",   "dealers"),
    ("call_mode",           "Dealer Calls: Call Mode",      "dealers"),
    ("call_type",           "Dealer Calls: Call Type",      "dealers"),
    # ── CRM ────────────────────────────────────────────────────────
    ("crm_source_type",     "CRM: Source Type",             "crm"),
    ("crm_material_type",   "CRM: Material Type",           "crm"),
    ("crm_buyer_type",      "CRM: Buyer Type",              "crm"),
    ("crm_priority",        "CRM: Deal Priority",           "crm"),
    ("crm_activity_type",   "CRM: Activity Type",           "crm"),
    ("crm_activity_outcome","CRM: Activity Outcome",        "crm"),
    ("crm_credit_days",     "CRM: Credit Days (Accounts)",  "crm"),
    ("crm_gtm",             "CRM: GTM (Deals)",             "crm"),          # 2026-12-09
    ("service_category",    "Line Item Master: Service Category",  "crm"),   # 2026-12-09
    ("solution_category",   "Line Item Master: Solution Category", "crm"),   # 2026-12-09
    ("crm_person_role",     "CRM: Person Role (Accounts)",  "crm"),   # 2026-12-02: Account Create/Edit, Location Mapping, Upload Teams
    # ── WhatsApp / Market / Attendance / QA ───────────────────────
    ("whatsapp_message_type", "WhatsApp: Message Type",     "other_modules"),
    ("whatsapp_group_category", "WhatsApp: Group Category", "other_modules"),
    ("market_trade_type",   "Market: Trade Type",           "other_modules"),
    ("market_item_category","Market: Item Category",        "other_modules"),
    ("market_condition",    "Market: Item Condition",       "other_modules"),
    ("attendance_status",   "Attendance: Status",           "other_modules"),
    ("qa_environment",      "QA: Test Environment",         "other_modules"),
    ("ticket_group",        "Ticket Board: Group",          "other_modules"),   # 2026-11-13
    # ── Telecalling ────────────────────────────────────────────────
    ("tc_category",         "Telecalling: Category",         "sales"),
    ("tc_model",            "Telecalling: Model",            "sales"),
    ("tc_configuration",    "Telecalling: Configuration",    "sales"),
    ("tc_deal_status",      "Telecalling: Status",           "sales"),
    ("tc_whom_to_sell",     "Telecalling: Whom To Sale",     "sales"),
    ("tc_deals_in",         "Telecalling: Deals In",         "sales"),
    ("tc_stock_type",       "Telecalling: Ready / Lot",      "sales"),
    # ── Assign Social Leads ────────────────────────────────────────
    ("asl_status",          "Assign Leads: Status",          "sales"),
    # ── Product Model Names (2026-11-06) ────────────────────────────
    ("product_model_name",  "Product Model Names",           "laptop"),
]

# Dropdowns whose values belong to a value of another dropdown (2026-11-06):
# category -> the category its parent comes from.
PARENT_CATEGORIES = {"product_model_name": "brand",
                     "india_zone": "dealer_state"}   # India Zones: each value (zone) belongs to a State (2026-12-08)
# What the parent is called on the page / its column in the CSV files (2026-12-08)
PARENT_LABELS = {"product_model_name": "Make", "india_zone": "State"}
PARENT_COLS = {"product_model_name": "make", "india_zone": "state"}
VALUE_LABELS = {"product_model_name": "Model Name", "india_zone": "Zone"}

# Group by tab
TABS = [
    ("laptop",    "Device / Laptop",  "bi-laptop"),
    ("repair",    "Repair & QC",      "bi-tools"),
    ("inventory", "Inventory",        "bi-box-seam"),
    ("sales",     "Sales & Returns",  "bi-receipt"),
]


@router.get("", response_class=HTMLResponse)
async def master_list(
    request: Request,
    main_tab: str = "dropdowns",
    role: str = "",
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    """Single entry point for BOTH tabs.

    Always loads the dropdown-config accordion data AND the permission-matrix
    data, so either tab renders correctly regardless of which one is active.
    """
    if main_tab != "dropdowns" and current_user.role != UserRole.admin:   # the other tabs: admins only
        return RedirectResponse(url="/admin/master?main_tab=dropdowns&error=Only+an+admin+can+open+that+tab", status_code=302)
    if main_tab in ("system_colors", "email"):   # moved to Extra Settings (2026-11-16)
        qs = "&".join(f"{k}={v}" for k, v in request.query_params.items() if k != "main_tab")
        return RedirectResponse(url=f"/admin/extra-settings?tab={main_tab}" + (f"&{qs}" if qs else ""), status_code=302)
    result = await db.execute(
        select(MasterData).order_by(MasterData.category, MasterData.display_order, MasterData.value)
    )
    items = result.scalars().all()
    grouped = {}
    for cat_key, cat_label, cat_tab in CATEGORIES:
        its = [i for i in items if i.category == cat_key]
        if cat_key in PARENT_CATEGORIES:     # grouped by Make, then name (2026-11-06)
            its.sort(key=lambda i: ((i.parent or "~").lower(), i.value.lower()))
        grouped[cat_key] = {
            "label": cat_label,
            "tab": cat_tab,
            "items": its,
        }

    # Build accordion sections with data attached
    accordion_data = []
    for sec in ACCORDION_SECTIONS:
        cats = []
        for ck in sec["cat_keys"]:
            if ck in grouped:
                cats.append({"key": ck, **grouped[ck]})
        accordion_data.append({**sec, "categories": cats})

    # ── Permission-matrix data (always loaded so Tab 2 works) ────────────────
    # Same role list + display labels as the Add User page (models.user.ROLE_LABELS
    # + custom roles), so "Cosmetic Manager" / "Store Manager" etc. never drift
    # out of sync between the two dropdowns.
    all_roles, _ = await _role_data(db)

    # Default selected role: requested role, else first non-admin role
    selected_role = role
    if not selected_role and len(all_roles) > 1:
        selected_role = all_roles[1][0]

    perm_rows = {}
    if selected_role:
        rows = (await db.execute(
            select(RoleModulePermission)
            .where(RoleModulePermission.role_name == selected_role)
        )).scalars().all()
        perm_rows = {r.module: r for r in rows}

    custom_roles_q2 = await db.execute(select(CustomRole).order_by(CustomRole.display_name))
    custom_roles_list = custom_roles_q2.scalars().all()

    # ── Role Additional Permissions data (Tab 3) ──────────────────────────────
    additional_perm_row = None
    if selected_role:
        additional_perm_row = (await db.execute(
            select(RoleAdditionalPermission).where(RoleAdditionalPermission.role_name == selected_role)
        )).scalar_one_or_none()

    # Activity Board Cards (2026-11-15): ticks per role, default = old behaviour
    from services.ab_cards import grouped as ab_grouped, role_cards, default_cards
    ab_cards_sel = None
    if selected_role and selected_role != "admin":
        ab_cards_sel = await role_cards(db, selected_role)
        if ab_cards_sel is None:
            ab_cards_sel = default_cards(selected_role)

    # Default landing page (2026-11-15): pages this role can open
    landing_opts, landing_sel, landing_default = [], "", ""
    if selected_role:
        from services import landing as _landing
        landing_opts = _landing.options(selected_role)
        landing_sel = await _landing.stored(db, selected_role)
        landing_default = dict((u, l) for _m, l, u in _landing._pages()).get(
            _landing.default_for(selected_role), _landing.default_for(selected_role))

    # ── Pricing Visibility data (Tab 4, Batch 9) ──────────────────────────────
    # One row per role (built-in + custom), default True (visible) when no
    # RoleAdditionalPermission row exists yet for that role — matches
    # can_view_pricing()'s permissive-by-default convention.
    all_add_perm_rows = (await db.execute(select(RoleAdditionalPermission))).scalars().all()
    pricing_by_role = {r.role_name: r.can_view_pricing for r in all_add_perm_rows}
    set_price_by_role = {r.role_name: (True if r.can_set_price is None else r.can_set_price)
                         for r in all_add_perm_rows}
    # (role value, label, Pricing Visible, Set Price) — Set Price controls the
    # Set price buttons on Ready to Sale.
    pricing_rows = [
        (rval, rlabel, pricing_by_role.get(rval, True), set_price_by_role.get(rval, True))
        for rval, rlabel in all_roles if rval != "admin"
    ]

    # ── Sub Admin Role data (item 7) ──────────────────────────────────────────
    # Always scoped to the fixed 'sub_admin' role (unlike the general matrix,
    # which follows the role dropdown). Includes the admin-only surfaces so an
    # admin can hand sub_admin the Admin Settings accordion and its pages.
    sub_admin_rows = (await db.execute(
        select(RoleModulePermission).where(RoleModulePermission.role_name == SUB_ADMIN_ROLE)
    )).scalars().all()
    sub_admin_perm_rows = {r.module: r for r in sub_admin_rows}

    # ── Global Visibility data ────────────────────────────────────────────────
    global_visibility_rows = [
        (mod_key, mod_label, get_cached_module_hidden(mod_key))
        for mod_key, mod_label in GLOBAL_VISIBILITY_MODULES
    ]

    return templates.TemplateResponse("admin/master.html", {
        "request": request,
        "grouped": grouped,
        "categories": CATEGORIES,
        "parent_categories": PARENT_CATEGORIES,
        "parent_labels": PARENT_LABELS, "value_labels": VALUE_LABELS,
        "tabs": TABS,
        "accordion_data": accordion_data,
        "current_user": current_user,
        # Permission tab data
        "all_roles": all_roles,
        "selected_role": selected_role,
        "perm_rows": perm_rows,
        "default_disabled_modules": DEFAULT_DISABLED_MODULES,
        "perm_modules": perm_modules_in_sidebar_order(),
        "perm_module_names": perm_module_display_names(),
        "perm_actions": PERM_ACTIONS,
        "module_actions": module_action_map(),
        "custom_roles_list": custom_roles_list,
        # Additional permissions tab data
        "additional_perms": ADDITIONAL_PERMS,
        "additional_perm_row": additional_perm_row,
        "landing_opts": landing_opts, "landing_sel": landing_sel, "landing_default": landing_default,
        "ab_cards": ab_grouped(), "ab_cards_sel": ab_cards_sel or set(),
        # Pricing Visibility tab data
        "pricing_rows": pricing_rows,
        # Sub Admin Role tab data (item 7)
        "sub_admin_modules": SUB_ADMIN_MODULES,
        "sub_admin_perm_rows": sub_admin_perm_rows,
        "sub_admin_role": SUB_ADMIN_ROLE,
        # Global Visibility tab data
        "global_visibility_rows": global_visibility_rows,
        **(await _mfa_tab_data(db) if main_tab == "mfa" else {}),
    })


# ── System Colors tab (2026-11-08, Pankaj) ─────────────────────────────────
def _system_colors_ctx() -> dict:
    from services import system_colors as sc
    values = sc.current_values()
    groups = []
    for gkey, glabel in sc.GROUPS:
        rows = [{"key": t[0], "label": t[1], "vars": t[3], "usage": t[6],
                 "light": values[t[0]]["light"], "dark": values[t[0]]["dark"],
                 "def_light": t[4].lower(), "def_dark": t[5].lower()}
                for t in sc.TOKENS if t[2] == gkey]
        groups.append({"key": gkey, "label": glabel, "rows": rows})
    return {"sc_groups": groups, "sc_default_mode": sc.default_mode(),
            "sc_reference": sc.DESIGN_REFERENCE, "sc_fixed": sc.FIXED_REFERENCE}


async def _save_setting(db: AsyncSession, key: str, value: str, description: str, username: str) -> None:
    row = (await db.execute(select(AppSetting).where(AppSetting.key == key))).scalar_one_or_none()
    if row:
        row.value = value
        row.updated_by = username
    else:
        db.add(AppSetting(key=key, value=value, description=description, updated_by=username))


@router.post("/system-colors/save")
async def save_system_colors(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_module_perm("extra_settings", "edit")),
):
    """Save every colour token (Light and Dark) and the default mode for users.
    Applies app-wide at once (in-memory cache + AppSetting rows)."""
    from services import system_colors as sc
    form = await request.form()
    values, bad = {}, []
    for key in sc.DEFAULTS:
        values[key] = {}
        for mode in ("light", "dark"):
            v = (form.get(f"c_{key}_{mode}") or "").strip().lower()
            if not v:
                v = sc.DEFAULTS[key][mode]
            if not sc.valid_hex(v):
                bad.append(f"{key} ({mode})")
                v = sc.DEFAULTS[key][mode]
            values[key][mode] = v
    if bad:
        return RedirectResponse(url="/admin/extra-settings?tab=system_colors&error=Not+a+colour:+" + "+".join(bad)[:150],
                                status_code=302)
    mode = (form.get("default_mode") or "light").strip().lower()
    mode = mode if mode in ("light", "dark") else "light"
    raw = sc.overrides_json(values)
    await _save_setting(db, sc.SETTING_KEY, raw, "System Colors: changed colour tokens (Light/Dark)", current_user.username)
    await _save_setting(db, sc.MODE_KEY, mode, "System Colors: default Light/Dark mode for users", current_user.username)
    await db.commit()
    sc.apply_loaded(raw, mode)
    return RedirectResponse(url="/admin/extra-settings?tab=system_colors&success=System+colours+saved", status_code=302)


@router.post("/system-colors/reset")
async def reset_system_colors(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_module_perm("extra_settings", "edit")),
):
    """Reset every colour to the Design System default (keeps the default mode)."""
    from services import system_colors as sc
    await _save_setting(db, sc.SETTING_KEY, "{}", "System Colors: changed colour tokens (Light/Dark)", current_user.username)
    await db.commit()
    sc.apply_loaded("{}", sc.default_mode())
    return RedirectResponse(url="/admin/extra-settings?tab=system_colors&success=Colours+reset+to+the+Design+System",
                            status_code=302)


# ── Email tab (2026-11-09, Pankaj): notifications also go by email ──────────
async def _email_ctx(db: AsyncSession) -> dict:
    """Mail server status for the Email tab — never the password."""
    from services import email_notify as en
    from sqlalchemy import func as _f
    active = (await db.execute(select(_f.count()).select_from(User).where(User.status == True))).scalar() or 0  # noqa: E712
    with_email = (await db.execute(select(_f.count()).select_from(User).where(
        User.status == True, User.email.isnot(None), User.email.like("%@%")))).scalar() or 0  # noqa: E712
    boxes = []
    for key, label, prefix, cfg in (("main", "Main mailbox", "OXYPC_SMTP", en.settings()),
                                    ("backup", "Backup mailbox", "OXYPC_SMTP2", en.backup_settings())):
        boxes.append({"key": key, "label": label, "prefix": prefix, "ready": en.is_configured(cfg),
                      "host": cfg["host"], "port": cfg["port"], "user": cfg["user"], "from": cfg["from"],
                      "security": cfg["security"], "has_password": bool(cfg["password"]),
                      "reply_to": cfg["reply_to"], "method": cfg["method"],
                      "tenant_id": cfg["tenant_id"], "client_id": cfg["client_id"],
                      "has_secret": bool(cfg["client_secret"])})
    from services import email_inbox as ei
    ic = ei.settings()
    inbox = {k: ic[k] for k in ("enabled", "method", "address", "host", "port", "ssl", "user", "folder", "interval")}
    inbox["has_pass"] = bool(ic["password"])            # never the password itself
    inbox["ready"] = ei.ready(ic)
    inbox["graph_ok"] = bool(en.settings()["tenant_id"] and en.settings()["client_id"] and en.settings()["client_secret"])
    return {"em_configured": en.is_configured(), "em_boxes": boxes,
            "em_public_url": en.settings()["public_url"],
            "em_active": active, "em_with_email": with_email,
            "em_inbox": inbox, "em_inbox_last": await ei.last_status(db), "em_intervals": ei.INTERVALS}


@router.post("/email/test")
async def send_test_email(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(real_admin),
):
    """Send one test email to the address typed (default: the admin's own)."""
    from urllib.parse import quote_plus
    from services import email_notify as en
    form = await request.form()
    to = (form.get("to") or current_user.email or "").strip()
    box = "backup" if form.get("box") == "backup" else "main"
    back = "/admin/extra-settings?tab=email"
    if not to or "@" not in to:
        return RedirectResponse(url=back + "&error=" + quote_plus(
            "Enter an email address (your profile has none)."), status_code=302)
    try:
        await en.send_now([to], f"Test email ({box} mailbox)",
                          f"This is a test from {_wl_short()} ERP through the {box} mailbox, sent by "
                          f"{current_user.full_name or current_user.username}. "
                          "If you can read this, email notifications are working.", box=box)
    except Exception as e:
        return RedirectResponse(url=back + "&error=" + quote_plus(f"Test email ({box} mailbox) not sent: {en.friendly(e)}"[:500]),
                                status_code=302)
    return RedirectResponse(url=back + "&success=" + quote_plus(f"Test email sent to {to} through the {box} mailbox"),
                            status_code=302)


@router.post("/email/settings")
async def save_email_settings(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(real_admin),
):
    """Save one mailbox's settings into the server's .env (2026-11-11, Pankaj).
    Only the SMTP keys — services/env_settings.py refuses anything else. The
    password box is never pre-filled: left empty = keep the current one."""
    import os
    from urllib.parse import quote_plus
    from services.audit_engine import audit
    form = await request.form()
    box = "backup" if form.get("box") == "backup" else "main"
    prefix = "OXYPC_SMTP2" if box == "backup" else "OXYPC_SMTP"
    back = "/admin/extra-settings?tab=email"
    g = lambda k: (form.get(k) or "").strip()  # noqa: E731
    host, port, security, user, sender = g("host"), g("port"), g("security").lower(), g("user"), g("from")
    reply_to = g("reply_to")
    # Sending method (2026-11-24): smtp (Gmail / any mail server) or graph
    # (Microsoft 365 app: Tenant ID, Client ID, Client Secret — no password).
    method = "graph" if g("method") == "graph" else "smtp"
    tenant_id, client_id = g("tenant_id"), g("client_id")
    if form.get("turn_off") == "1":
        host = port = security = user = sender = reply_to = tenant_id = client_id = ""
        method = ""
    elif method == "graph":
        from email.utils import parseaddr as _pa
        has_secret = bool(form.get("client_secret") or os.environ.get(f"{prefix}_CLIENT_SECRET"))
        if not (tenant_id and client_id and has_secret):
            return RedirectResponse(url=back + "&error=" + quote_plus(
                "Microsoft 365 needs the Tenant ID, Client ID and Client Secret from your admin"), status_code=302)
        if "@" not in _pa(sender)[1]:
            return RedirectResponse(url=back + "&error=" + quote_plus(
                "Enter the Sent from mailbox, e.g. admin.alerts@oxypc.com"), status_code=302)
        host = port = security = user = ""          # not used by Graph
    else:
        tenant_id = client_id = ""
    # Several reply addresses, separated by commas (2026-12-13, Pankaj): each one is checked.
    _rt = [a.strip() for a in reply_to.replace(";", ",").split(",") if a.strip()]
    reply_to = ", ".join(_rt)
    if len(_rt) > 5 or any(("@" not in a or " " in a or a.count("@") != 1 or "." not in a.rsplit("@", 1)[1]) for a in _rt):
        return RedirectResponse(url=back + "&error=" + quote_plus("Reply to: enter up to 5 email addresses separated by commas, e.g. info@company.com, support@company.com"), status_code=302)
    if port and not (port.isdigit() and 0 < int(port) < 65536):
        return RedirectResponse(url=back + "&error=" + quote_plus("Port must be a number, e.g. 587 or 465"), status_code=302)
    if security not in ("", "starttls", "ssl", "none"):
        security = ""
    if method == "smtp" and host and not (user or sender):
        return RedirectResponse(url=back + "&error=" + quote_plus("Enter the mailbox (login) or Sent from address"), status_code=302)
    changes = {f"{prefix}_HOST": host, f"{prefix}_PORT": port, f"{prefix}_SECURITY": security,
               f"{prefix}_USER": user, f"{prefix}_FROM": sender, f"{prefix}_REPLY_TO": reply_to,
               f"{prefix}_METHOD": "graph" if method == "graph" else "",
               f"{prefix}_TENANT_ID": tenant_id, f"{prefix}_CLIENT_ID": client_id}
    pw = form.get("password") or ""
    if form.get("turn_off") == "1" or form.get("clear_password") == "1" or method == "graph":
        changes[f"{prefix}_PASSWORD"] = ""
    elif pw:
        changes[f"{prefix}_PASSWORD"] = pw
    secret = form.get("client_secret") or ""
    if form.get("turn_off") == "1" or method == "smtp":
        changes[f"{prefix}_CLIENT_SECRET"] = ""
    elif secret:
        changes[f"{prefix}_CLIENT_SECRET"] = secret
    if box == "main" and "public_url" in form:
        changes["OXYPC_PUBLIC_URL"] = g("public_url").rstrip("/")
    _secret = lambda k: k.endswith("_PASSWORD") or k.endswith("_CLIENT_SECRET")  # noqa: E731
    old = {k: ("(set)" if _secret(k) and os.environ.get(k) else os.environ.get(k) or "") for k in changes}
    # Saved in the database (2026-11-30): .env inside the Docker container was
    # lost on every rebuild. Passwords are encrypted (services/email_store.py).
    from services import email_store
    try:
        changed = await email_store.save(db, changes, current_user.username)
    except ValueError as e:
        return RedirectResponse(url=back + "&error=" + quote_plus(f"Not saved: {e}"[:300]), status_code=302)
    if not changed:
        await db.commit()
        return RedirectResponse(url=back + "&success=" + quote_plus("Nothing changed"), status_code=302)
    new = {k: ("(set)" if _secret(k) and v else v) for k, v in changes.items()}
    await audit(db, action="EMAIL_SETTINGS_SAVED", user=current_user, table_name="app_settings",
                record_id=box, old_value={k: old[k] for k in changed},
                new_value={k: new[k] for k in changed}, request=request)   # never the password itself
    await db.commit()
    label = "Backup" if box == "backup" else "Main"
    msg = f"{label} mailbox turned off" if form.get("turn_off") == "1" else f"{label} mailbox saved — send a test email to check it"
    return RedirectResponse(url=back + "&success=" + quote_plus(msg), status_code=302)


# ── Incoming email -> tickets (2026-12-17, Pankaj) ──────────────────────────
@router.post("/email/inbox")
async def save_email_inbox(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(real_admin),
):
    """Support mailbox read by services/email_inbox.py. Gmail / any server over
    IMAP, or Microsoft 365 (Graph, with the main mailbox's app). The password
    box is never pre-filled: empty = keep the saved one."""
    import os
    from urllib.parse import quote_plus
    from services import email_store, email_inbox as ei
    from services.audit_engine import audit
    form = await request.form()
    back = "/admin/extra-settings?tab=email"
    g = lambda k: (form.get(k) or "").strip()  # noqa: E731
    err = lambda m: RedirectResponse(url=back + "&error=" + quote_plus(m) + "#emInbox", status_code=302)  # noqa: E731
    method = "graph" if g("method") == "graph" else "imap"
    address = g("address").lower()
    host, port, user, folder, interval = g("host"), g("port") or "993", g("user"), g("folder") or "INBOX", g("interval") or "5"
    enabled = "1" if g("enabled") == "1" else ""
    use_ssl = "0" if g("ssl") == "0" else ""
    from services.ticket_board import is_valid_email
    if address and not is_valid_email(address):
        return err("Support email address: enter one valid address, e.g. support@company.com")
    if not (port.isdigit() and 0 < int(port) < 65536):
        return err("IMAP port must be a number, e.g. 993")
    if not interval.isdigit() or int(interval) not in ei.INTERVALS:
        interval = "5"
    if any(c in folder for c in '"\\\r\n'):
        return err("Folder name has characters that are not allowed")
    if method == "graph":
        host = user = ""
    changes = {"OXYPC_INBOX_ENABLED": enabled, "OXYPC_INBOX_METHOD": "graph" if method == "graph" else "",
               "OXYPC_INBOX_ADDRESS": address, "OXYPC_INBOX_HOST": host,
               "OXYPC_INBOX_PORT": "" if port == "993" else port, "OXYPC_INBOX_SSL": use_ssl,
               "OXYPC_INBOX_USER": user, "OXYPC_INBOX_FOLDER": "" if folder == "INBOX" else folder,
               "OXYPC_INBOX_INTERVAL": "" if interval == "5" else interval}
    pw = form.get("password") or ""
    if form.get("clear_password") == "1" or method == "graph":
        changes["OXYPC_INBOX_PASSWORD"] = ""
    elif pw:
        changes["OXYPC_INBOX_PASSWORD"] = pw
    if enabled and not address:
        return err("Enter the support email address before turning incoming email on")
    old = {k: ("(set)" if k.endswith("PASSWORD") and os.environ.get(k) else os.environ.get(k) or "") for k in changes}
    was_on = os.environ.get("OXYPC_INBOX_ENABLED") == "1"
    try:
        changed = await email_store.save(db, changes, current_user.username)
    except ValueError as e:
        return err(f"Not saved: {e}"[:300])
    if enabled and not was_on:
        await ei.mark_turned_on(db)       # older mail in the inbox is left alone (2026-12-18)
    if changed:
        new = {k: ("(set)" if k.endswith("PASSWORD") and v else v) for k, v in changes.items()}
        await audit(db, action="EMAIL_INBOX_SAVED", user=current_user, table_name="app_settings",
                    record_id="email_inbox", old_value={k: old[k] for k in changed},
                    new_value={k: new[k] for k in changed}, request=request)   # never the password itself
    await db.commit()
    cfg = ei.settings()
    msg = "Incoming email saved" + ("" if not cfg["enabled"] else (" — on, checked every %d min" % cfg["interval"]))
    if cfg["enabled"] and not ei.ready(cfg):
        msg += ". Not ready yet: " + ("set up the main mailbox as Microsoft 365 first" if cfg["method"] == "graph"
                                       else "enter the IMAP server, login and App Password")
    return RedirectResponse(url=back + "&success=" + quote_plus(msg) + "#emInbox", status_code=302)


@router.post("/email/inbox/check")
async def check_email_inbox(
    request: Request,
    current_user: User = Depends(real_admin),
):
    """Check now: read the support mailbox at once; JSON list of what happened."""
    from services import email_inbox as ei
    return JSONResponse(await ei.check_now(source=f"Check now by {current_user.username}"))


# ── MFA (2-Step Login) tab (2026-11-29, Pankaj) ──────────────────────────────
async def _mfa_tab_data(db) -> dict:
    from services.mfa import mfa_roles, backup_codes_left
    on = set(await mfa_roles(db))
    all_roles, _ = await _role_data(db)
    counts = dict((await db.execute(
        select(User.role, func.count()).where(User.status == True).group_by(User.role))).all())   # noqa: E712
    counts = {getattr(k, "value", None) or str(k): v for k, v in counts.items()}
    users = (await db.execute(select(User).where(User.mfa_secret.isnot(None)).order_by(User.full_name))).scalars().all()
    return {
        "mfa_role_rows": [(rv, rl, rv in on, counts.get(rv, 0)) for rv, rl in all_roles],
        "mfa_users": [{"id": str(u.id), "name": u.full_name or u.username, "username": u.username,
                       "role": getattr(u.role, "value", None) or str(u.role), "done": bool(u.mfa_enabled),
                       "codes_left": backup_codes_left(u)} for u in users],
    }


@router.post("/mfa/roles")
async def mfa_role_toggle(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(real_admin),
):
    """AJAX switch: a role must (or no longer must) use 2-Step Login."""
    from services.mfa import mfa_roles, set_mfa_roles
    from services.audit_engine import audit
    form = await request.form()
    role = (form.get("role") or "").strip()
    enabled = (form.get("enabled") or "").strip() == "1"
    all_roles, _ = await _role_data(db)
    if role not in {rv for rv, _l in all_roles}:
        return JSONResponse({"error": "Unknown role"}, status_code=400)
    roles = set(await mfa_roles(db))
    roles.add(role) if enabled else roles.discard(role)
    await set_mfa_roles(db, roles, current_user.username)
    await audit(db, user=current_user, action="MFA_ROLE_ON" if enabled else "MFA_ROLE_OFF",
                table_name="app_settings", record_id="mfa_roles", new_value={"role": role, "enabled": enabled},
                request=request)
    await db.commit()
    return JSONResponse({"success": True, "role": role, "enabled": enabled})


@router.post("/mfa/reset/{user_id}")
async def mfa_reset_user(
    user_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(real_admin),
):
    """Lost phone: clear a user's 2-Step Login setup — they scan a new QR at
    their next login (if their role still needs it)."""
    import uuid as _uuid
    from services.audit_engine import audit
    try:
        u = await db.get(User, _uuid.UUID(user_id))
    except ValueError:
        u = None
    if u is None:
        return RedirectResponse(url="/admin/master?main_tab=mfa&error=User+not+found", status_code=303)
    u.mfa_secret, u.mfa_enabled, u.mfa_backup_codes = None, False, None
    await audit(db, user=current_user, action="MFA_RESET", table_name="users", record_id=str(u.id),
                new_value={"username": u.username}, request=request)
    await db.commit()
    from urllib.parse import quote
    return RedirectResponse(url="/admin/master?main_tab=mfa&success=" + quote(
        f"2-Step Login reset for {u.full_name or u.username}"), status_code=303)


@router.post("/global-visibility/toggle")
async def toggle_global_visibility(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(real_admin),
):
    """AJAX toggle: hide/show one module from the sidebar for every user,
    admin included (see GLOBAL_VISIBILITY_MODULES / module_hidden())."""
    form = await request.form()
    module_key = (form.get("module_key") or "").strip()
    hidden = (form.get("hidden") or "").strip() == "1"

    if not module_key:
        return JSONResponse({"error": "module_key required"}, status_code=400)
    if module_key == "admin_master":
        return JSONResponse({"error": "Master Data cannot be hidden — it's where this toggle lives"},
                            status_code=400)

    setting_key = f"{GLOBAL_HIDDEN_PREFIX}{module_key}"
    existing = (await db.execute(
        select(AppSetting).where(AppSetting.key == setting_key)
    )).scalar_one_or_none()

    value = "1" if hidden else "0"
    if existing:
        existing.value = value
        existing.updated_by = current_user.username
    else:
        db.add(AppSetting(
            key=setting_key,
            value=value,
            description=f"Global sidebar visibility for {module_key}",
            updated_by=current_user.username,
        ))

    await db.commit()
    set_cached_module_hidden(module_key, hidden)
    return JSONResponse({"success": True, "module_key": module_key, "hidden": hidden})


@router.post("/add")
async def add_master_value(
    category: str = Form(...),
    value: str = Form(...),
    description: str = Form(""),
    parent: str = Form(""),          # Product Model Names: the Make (2026-11-06)
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    value = value.strip()
    if category in MASTER_SIZE_CATEGORIES:  # "12GB" -> "12 GB" (2026-10-19)
        value = space_size_unit(value)
    parent = parent.strip()[:200] or None if category in PARENT_CATEGORIES else None
    if category in PARENT_CATEGORIES and not parent:
        return RedirectResponse(url="/admin/master?error=Select+the+" + PARENT_LABELS.get(category, "Make"), status_code=302)
    if category == "india_zone":   # one zone per state (2026-12-08)
        from utils.master_data import _pkey
        for (p_,) in (await db.execute(select(MasterData.parent).where(MasterData.category == "india_zone"))).all():
            if _pkey(p_) == _pkey(parent):
                from urllib.parse import quote
                return RedirectResponse(url="/admin/master?error=" + quote(f"{parent} already has a zone — edit that entry instead"), status_code=302)
    existing = await db.execute(
        select(MasterData).where(MasterData.category == category, MasterData.value == value,
                                 func.coalesce(MasterData.parent, "") == (parent or ""))
    )
    if existing.scalar_one_or_none():
        return RedirectResponse(url=f"/admin/master?error=Value+already+exists+in+{category}", status_code=302)
    item = MasterData(category=category, value=value, description=description.strip() or None, parent=parent)
    db.add(item)
    await db.commit()
    await refresh_master_cache(db)
    cat_tab = dict((c[0], c[2]) for c in CATEGORIES).get(category, 'laptop')
    return RedirectResponse(url=f"/admin/master?success=Value+added&tab={cat_tab}", status_code=302)


@router.post("/product-model-names/reload")
async def reload_product_model_names(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    """Product Model Names "Reload" (2026-11-06, Pankaj; add-only again 2026-12-10):
    adds every Make + Model pair on the tags whose model name is not in the list yet. The model is
    named the way the Data Fixes "Product Model Name" card names it (capitals
    / spaces / punctuation ignored when comparing); the Make is the matching
    "Device Brands" value (else the tags' most-used spelling of it). A model
    under several Makes gets one entry per Make. Entries already in the list
    are left as they are (also if edited or disabled); nothing is deleted."""
    from services.audit_engine import audit
    from services.model_names import tag_models
    from utils.model_name import model_key
    cat = "product_model_name"
    found = await tag_models(db)   # Make + Model + Category on the tags (2026-12-11)
    pairs = {k: (v["make"], v["name"]) for k, v in found.items()}
    cat_of = {k: v["category"] for k, v in found.items()}
    # Add only what is missing (2026-12-10, Pankaj, second change the same day):
    # every Reload adds the model names on the tags that the list does not have yet,
    # and leaves the names already there as they are (also edited or disabled ones).
    # "Already there" = the same model name under any Make, compared ignoring
    # capitals / spaces / punctuation — so a tag with the wrong Make does not put a
    # second copy of a model under another brand.
    from sqlalchemy.exc import IntegrityError
    existing = (await db.execute(select(MasterData).where(MasterData.category == cat))).scalars().all()
    have = {model_key(r.value) for r in existing}
    # Category (2026-12-11, Pankaj): kept in the entry's description; filled from the
    # tags where it is still blank (a Category typed by hand is not changed).
    by_model = {}
    for k, c in cat_of.items():
        if c:
            by_model.setdefault(k[1], c)
    cat_filled = 0
    for r in existing:
        if not (r.description or "").strip():
            c = cat_of.get((model_key(r.parent or ""), model_key(r.value))) or by_model.get(model_key(r.value))
            if c:
                r.description = c[:500]
                cat_filled += 1
    pairs = {k: v for k, v in pairs.items() if k[1] not in have}
    added = []
    skipped_dup = 0
    seen_exact = set()
    for key, (make, name) in sorted(pairs.items(), key=lambda kv: ((kv[1][0] or "~").lower(), kv[1][1].lower())):
        ex = model_key(name)          # one entry per model name, first Make wins
        if ex in seen_exact:
            continue
        seen_exact.add(ex)
        # Each insert in its own savepoint: a row the database still refuses (e.g. an
        # older unique rule on category + value) is skipped, not a 500 for the page.
        try:
            async with db.begin_nested():
                db.add(MasterData(category=cat, value=name[:200], parent=(make or None) and make[:200],
                                  description=(cat_of.get(key) or None), is_active=True))
                await db.flush()
        except IntegrityError:
            skipped_dup += 1
            continue
        added.append(f"{make or '(no Make)'} / {name}")
    await audit(db, user=current_user, action="MASTER_MODEL_NAMES_RELOAD", table_name="master_data",
                record_id=f"{len(added)} names", new_value={"category": cat, "added": added[:3000],
                                                            "count": len(added), "already_listed": len(have)},
                notes="Product Model Names: missing Make + Model pairs from the tags added.",
                request=request)
    await db.commit()
    await refresh_master_cache(db)
    from urllib.parse import quote
    no_make = sum(1 for (pk, _k) in pairs if not pk)
    msg = ((f"Product Model Names reloaded: {len(added):,} new model name(s) from the tags added; "
            f"{len(have):,} already in the list were kept as they are.") if added else
           f"Product Model Names: nothing new — every model name on the tags is already in the list ({len(have):,}).")
    if no_make:
        msg += f" {no_make:,} new model(s) have tags with no Make — listed under (no Make)."
    if cat_filled:
        msg += f" Category filled on {cat_filled:,} existing name(s)."
    if skipped_dup:
        msg += f" {skipped_dup:,} skipped: the database refused a duplicate."
    return RedirectResponse(url=f"/admin/master?success={quote(msg)}#section-product_models", status_code=302)


@router.post("/brands/reload")
async def reload_device_brands(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    """Device Brands "Reload" (2026-11-16, Pankaj): adds every Brand used on
    the tags in All Inventories that the list doesn't have yet. Spellings are
    compared ignoring capitals / spaces / punctuation ("HP" = "h p"); a new
    brand is added in the tags' most-used spelling. Entries already in the
    list are left as they are (also if edited or disabled); nothing is deleted."""
    from models.device import Device
    from services.audit_engine import audit
    from utils.model_name import model_key, tidy
    cat = "brand"
    rows = (await db.execute(
        select(Device.brand, func.count()).where(Device.brand.isnot(None), Device.is_trashed.isnot(True))
        .group_by(Device.brand))).all()
    spellings: dict = {}
    for b, n in rows:
        t = tidy(b)
        k = model_key(t)
        if k:
            spellings.setdefault(k, {}).setdefault(t, 0)
            spellings[k][t] += int(n or 0)
    have = {model_key(v) for v in (await db.execute(
        select(MasterData.value).where(MasterData.category == cat))).scalars().all()}
    added = []
    for k, spells in sorted(spellings.items(), key=lambda kv: max(kv[1].items(), key=lambda x: x[1])[0].lower()):
        if k in have:
            continue
        name = max(spells.items(), key=lambda x: x[1])[0][:200]
        db.add(MasterData(category=cat, value=name, is_active=True))
        added.append(name)
        have.add(k)
    if added:
        await audit(db, user=current_user, action="MASTER_BRANDS_RELOAD", table_name="master_data",
                    record_id=f"{len(added)} brands", new_value={"category": cat, "added": added[:500],
                                                                 "count": len(added)},
                    notes="Device Brands: brands used on the tags added to Master Data.",
                    request=request)
    await db.commit()
    await refresh_master_cache(db)
    from urllib.parse import quote
    msg = (f"Device Brands reloaded: {len(added):,} new brand(s) added"
           + (f" ({', '.join(added[:15])}{'…' if len(added) > 15 else ''})" if added else "")
           + f", {len(spellings) - len(added):,} already in the list.")
    return RedirectResponse(url=f"/admin/master?success={quote(msg)}#section-device", status_code=302)


@router.post("/{item_id}/edit")
async def edit_master_value(
    request: Request,
    item_id: str,
    value: str = Form(...),
    description: str = Form(""),
    parent: str = Form(""),          # Product Model Names: the Make (2026-11-06)
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    result = await db.execute(select(MasterData).where(MasterData.id == item_id))
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(404)
    old_value, old_parent = item.value, item.parent
    item.value = value.strip()
    if item.category in MASTER_SIZE_CATEGORIES:  # "12GB" -> "12 GB" (2026-10-19)
        item.value = space_size_unit(item.value)
    item.description = description.strip() or None
    if item.category in PARENT_CATEGORIES and parent.strip():
        item.parent = parent.strip()[:200]
    msg = "Updated"
    # Product Model Names (2026-11-16, Pankaj): renaming a model renames it on
    # the tags it came from — same model (capitals / spaces / punctuation
    # ignored) under the same Make.
    if item.category == "product_model_name" and item.value and item.value != old_value:
        n = await _rename_model_on_tags(db, old_value, old_parent, item.value, current_user, request)
        msg = f"Updated — {n:,} tag{'' if n == 1 else 's'} renamed to {item.value}" if n else "Updated (no tags had this name)"
    await db.commit()
    await refresh_master_cache(db)
    cat_tab = dict((c[0], c[2]) for c in CATEGORIES).get(item.category, 'laptop')
    from urllib.parse import quote
    return RedirectResponse(url=f"/admin/master?success={quote(msg)}&tab={cat_tab}", status_code=302)


async def _rename_model_on_tags(db, old, old_make, new, user, request=None) -> int:
    """Devices whose Model matches `old` (model_key) and whose Brand matches
    the value's Make get Model = `new`. Audit row first; returns the count."""
    from sqlalchemy import func as _f, update as _update
    from models.device import Device
    from services.audit_engine import audit
    from utils.model_name import model_key, clear_cache
    key = model_key(old)
    if not key:
        return 0
    norm = lambda col: _f.regexp_replace(_f.lower(col), "[^a-z0-9]", "", "g")  # noqa: E731
    cond = [Device.model.isnot(None), norm(Device.model) == key]
    if old_make and model_key(old_make):
        cond.append(norm(Device.brand) == model_key(old_make))
    ids = (await db.execute(select(Device.id).where(*cond))).scalars().all()
    if not ids:
        return 0
    await audit(db, user=user, action="MASTER_MODEL_RENAMED_ON_TAGS", table_name="devices",
                record_id=f"bulk:{len(ids)}", old_value={"model": old, "make": old_make},
                new_value={"model": new, "tags": len(ids)},
                notes="Product Model Names edit: the new name copied to the tags with the old one.", request=request)
    await db.execute(_update(Device).where(Device.id.in_(ids)).values(model=new[:100] if new else new))
    clear_cache()
    return len(ids)


@router.post("/{item_id}/toggle")
async def toggle_master_value(
    item_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    result = await db.execute(select(MasterData).where(MasterData.id == item_id))
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(404)
    item.is_active = not item.is_active
    await db.commit()
    await refresh_master_cache(db)
    cat_tab = dict((c[0], c[2]) for c in CATEGORIES).get(item.category, 'laptop')
    return RedirectResponse(url=f"/admin/master?success=Updated&tab={cat_tab}", status_code=302)


@router.post("/{item_id}/delete")
async def delete_master_value(
    item_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    result = await db.execute(select(MasterData).where(MasterData.id == item_id))
    item = result.scalar_one_or_none()
    cat_tab = "laptop"
    if item:
        cat_tab = dict((c[0], c[2]) for c in CATEGORIES).get(item.category, 'laptop')
    await db.execute(delete(MasterData).where(MasterData.id == item_id))
    await db.commit()
    await refresh_master_cache(db)
    return RedirectResponse(url=f"/admin/master?success=Deleted&tab={cat_tab}", status_code=302)


@router.get("/export/{category}")
async def export_category_csv(category: str, db: AsyncSession = Depends(get_db), current_user: User = Depends(admin_only)):
    result = await db.execute(
        select(MasterData)
        .where(MasterData.category == category)
        .order_by(MasterData.display_order, MasterData.value)
    )
    items = result.scalars().all()
    output = io.StringIO()
    writer = csv.writer(output)
    linked = category in PARENT_CATEGORIES        # Product Model Names: + Make (2026-11-06)
    writer.writerow(([PARENT_COLS.get(category, "make")] if linked else []) + ["value", "description", "is_active", "display_order"])
    for item in items:
        writer.writerow(([item.parent or ""] if linked else [])
                        + [item.value, item.description or "", "yes" if item.is_active else "no", item.display_order])
    output.seek(0)
    return Response(
        content=output.getvalue().encode("utf-8-sig"),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=master_{category}.csv"}
    )


@router.get("/template/{category}")
async def download_category_template(category: str, current_user: User = Depends(admin_only)):
    output = io.StringIO()
    writer = csv.writer(output)
    if category == "india_zone":   # every state with its standard zone (2026-12-08)
        from models.master import INDIA_ZONE_DEFAULTS
        writer.writerow(["state", "value", "description"])
        for zone, states in INDIA_ZONE_DEFAULTS.items():
            for st in states:
                writer.writerow([st, zone, ""])
    elif category in PARENT_CATEGORIES:
        writer.writerow(["make", "value", "description"])
        writer.writerow(["Lenovo", "ThinkPad T14 Gen 1", "Optional description"])
    else:
        writer.writerow(["value", "description"])
        writer.writerow(["Example Value", "Optional description"])
    output.seek(0)
    return Response(
        content=output.getvalue().encode("utf-8-sig"),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=template_{category}.csv"}
    )


@router.post("/bulk-upload/{category}")
async def bulk_upload_category(
    category: str,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    # Validate category
    valid_cats = [c[0] for c in CATEGORIES]
    if category not in valid_cats:
        raise HTTPException(400, "Invalid category")

    content = await file.read()
    try:
        text = content.decode("utf-8-sig")
    except Exception:
        text = content.decode("latin-1")

    reader = csv.DictReader(io.StringIO(text))
    added = 0
    skipped = 0

    for row in reader:
        value = (row.get("value") or "").strip()
        if category in MASTER_SIZE_CATEGORIES:
            value = space_size_unit(value)
        if not value:
            continue
        description = (row.get("description") or "").strip() or None
        parent = ((row.get(PARENT_COLS.get(category, "make")) or row.get("parent") or "").strip()[:200] or None) \
            if category in PARENT_CATEGORIES else None
        if category == "india_zone":   # one zone per state: an uploaded state replaces its zone (2026-12-08)
            if not parent:
                skipped += 1
                continue
            from utils.master_data import _pkey
            cur = [m for m in (await db.execute(select(MasterData).where(MasterData.category == "india_zone"))).scalars().all()
                   if _pkey(m.parent) == _pkey(parent)]
            if cur:
                if cur[0].value == value:
                    skipped += 1
                else:
                    cur[0].value, cur[0].is_active = value, True
                    added += 1
                continue

        existing = await db.execute(
            select(MasterData).where(MasterData.category == category, MasterData.value == value,
                                     func.coalesce(MasterData.parent, "") == (parent or ""))
        )
        if existing.scalar_one_or_none():
            skipped += 1
            continue

        item = MasterData(category=category, value=value, description=description, parent=parent)
        db.add(item)
        added += 1

    await db.commit()
    await refresh_master_cache(db)
    cat_tab = dict((c[0], c[2]) for c in CATEGORIES).get(category, 'laptop')
    return RedirectResponse(
        url=f"/admin/master?success={added}+values+added,+{skipped}+skipped&tab={cat_tab}",
        status_code=302
    )


@router.get("/api/{category}", response_class=JSONResponse)
async def get_master_values(category: str, parent: str = "", db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(get_current_user)):
    """Active values of a dropdown. ?parent=<Make> (2026-11-06) lists only the
    values linked to that parent — e.g. /admin/master/api/product_model_name?parent=Lenovo."""
    if parent.strip():
        from utils.master_data import master_children
        return JSONResponse({"values": master_children(category, parent)})
    result = await db.execute(
        select(MasterData.value)
        .where(MasterData.category == category, MasterData.is_active == True)
        .order_by(MasterData.display_order, MasterData.value)
    )
    vals = []
    for (v,) in result.all():
        if v not in vals:
            vals.append(v)
    return JSONResponse({"values": vals})


# ── Permission Matrix Routes ──────────────────────────────────────────────────

@router.get("/permissions", response_class=HTMLResponse)
async def permissions_matrix(
    request: Request,
    role: str = "",
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(real_admin),
):
    """Render the Module Permissions tab (called via HTMX/JS or direct nav)."""
    # Same role list + display labels as the Add User page.
    all_roles, _ = await _role_data(db)

    selected_role = role or (all_roles[1][0] if len(all_roles) > 1 else "")

    # Load existing permissions for this role
    perm_rows = {}
    if selected_role:
        rows = (await db.execute(
            select(RoleModulePermission)
            .where(RoleModulePermission.role_name == selected_role)
        )).scalars().all()
        perm_rows = {r.module: r for r in rows}

    custom_roles_q2 = await db.execute(select(CustomRole).order_by(CustomRole.display_name))
    custom_roles_list = custom_roles_q2.scalars().all()

    return templates.TemplateResponse("admin/master.html", {
        "request": request,
        "current_user": current_user,
        # Dropdown config tab data (needed for base template render)
        "grouped": {},
        "categories": CATEGORIES,
        # The Dropdown Config script needs this on every render (2026-11-08:
        # its absence made this Permissions page a 500).
        "parent_categories": PARENT_CATEGORIES,
        "parent_labels": PARENT_LABELS, "value_labels": VALUE_LABELS,
        "tabs": TABS,
        "accordion_data": [],
        # Permission tab data
        "active_main_tab": "permissions",
        "all_roles": all_roles,
        "selected_role": selected_role,
        "perm_rows": perm_rows,
        "default_disabled_modules": DEFAULT_DISABLED_MODULES,
        "perm_modules": perm_modules_in_sidebar_order(),
        "perm_module_names": perm_module_display_names(),
        "perm_actions": PERM_ACTIONS,
        "module_actions": module_action_map(),
        "custom_roles_list": custom_roles_list,
    })


@router.get("/permissions/load", response_class=JSONResponse)
async def load_role_permissions(
    role: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(real_admin),
):
    """Return permission matrix for a role as JSON (used by JS when user changes role dropdown)."""
    rows = (await db.execute(
        select(RoleModulePermission).where(RoleModulePermission.role_name == role)
    )).scalars().all()
    data = {
        r.module: {
            "can_enable": r.can_enable,
            "can_add":    r.can_add,
            "can_edit":   r.can_edit,
            "can_upload": r.can_upload,
            "can_delete": True if r.can_delete is None else r.can_delete,
            "can_pricing": True if r.can_pricing is None else r.can_pricing,
            # Not set yet -> follows Pricing View (2026-11-03)
            "can_pricing_add": (True if r.can_pricing is None else r.can_pricing)
                               if r.can_pricing_add is None else r.can_pricing_add,
            "can_pricing_export": (True if r.can_pricing is None else r.can_pricing)
                                  if r.can_pricing_export is None else r.can_pricing_export,
            "can_export": True if r.can_export is None else r.can_export,
            "can_dashboard": bool(r.can_dashboard),   # off until ticked
        }
        for r in rows
    }
    return JSONResponse({"perms": data})


@router.post("/permissions/save")
async def save_role_permissions(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(real_admin),
):
    """Save the full permission matrix for one role. Replaces existing rows."""
    form = await request.form()
    role_name = (form.get("role_name") or "").strip()
    if not role_name:
        return RedirectResponse(url="/admin/master?main_tab=permissions&error=Role+name+required", status_code=302)

    # Delete only this tab's own module rows for the role — scoped to
    # PERM_MODULES keys so saving here for role_name='sub_admin' can never wipe
    # the synthetic 'admin_settings' row the Sub Admin Role tab (Tab 5) owns.
    await db.execute(delete(RoleModulePermission).where(
        RoleModulePermission.role_name == role_name,
        RoleModulePermission.module.in_([m for m, _ in PERM_MODULES]),
    ))

    # Re-insert from form — checkboxes only present when checked
    new_perms: dict = {}
    for mod_key, _mod_label in PERM_MODULES:
        can_enable = f"perm_{mod_key}_can_enable" in form
        can_add    = f"perm_{mod_key}_can_add"    in form
        can_edit   = f"perm_{mod_key}_can_edit"   in form
        can_upload = f"perm_{mod_key}_can_upload" in form
        can_delete  = f"perm_{mod_key}_can_delete"  in form
        can_pricing = f"perm_{mod_key}_can_pricing" in form
        can_pricing_add = f"perm_{mod_key}_can_pricing_add" in form
        can_pricing_export = f"perm_{mod_key}_can_pricing_export" in form
        can_export  = f"perm_{mod_key}_can_export"  in form
        from services.dash_access import DASH_MODULES
        can_dashboard = (f"perm_{mod_key}_can_dashboard" in form) if mod_key in DASH_MODULES else None
        db.add(RoleModulePermission(
            role_name  = role_name,
            module     = mod_key,
            can_enable = can_enable,
            can_add    = can_add,
            can_edit   = can_edit,
            can_upload = can_upload,
            can_delete  = can_delete,
            can_pricing = can_pricing,
            can_pricing_add = can_pricing_add,
            can_pricing_export = can_pricing_export,
            can_export  = can_export,
            can_dashboard = can_dashboard,
            updated_by = current_user.username,
        ))
        new_perms[mod_key] = {
            "enable": can_enable, "add": can_add,
            "edit":   can_edit,   "upload": can_upload,
            "delete": can_delete, "pricing": can_pricing,
            "pricing_add": can_pricing_add, "pricing_export": can_pricing_export,
            "export": can_export, "dashboard": can_dashboard,
        }

    await db.commit()

    # Refresh in-memory cache so enforcement takes effect immediately. Preserve
    # any cached keys outside PERM_MODULES (e.g. the synthetic 'admin_settings'
    # row the Sub Admin Role tab owns for role_name='sub_admin') — this save
    # only touched PERM_MODULES rows, so a flat overwrite would otherwise evict
    # them from memory even though their DB rows were left untouched.
    perm_module_keys = {m for m, _ in PERM_MODULES}
    preserved = {k: v for k, v in get_cached_perms(role_name).items() if k not in perm_module_keys}
    set_cached_perms(role_name, {**preserved, **new_perms})

    return RedirectResponse(
        url=f"/admin/master?main_tab=permissions&role={role_name}&success=Permissions+saved+for+{role_name}",
        status_code=302,
    )


@router.post("/permissions/save-additional")
async def save_additional_permissions(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(real_admin),
):
    """Save the Role Additional Permissions row for one role (upsert)."""
    form = await request.form()
    role_name = (form.get("role_name") or "").strip()
    if not role_name:
        return RedirectResponse(
            url="/admin/master?main_tab=additional_permissions&error=Role+name+required", status_code=302
        )

    values = {key: (f"add_perm_{key}" in form) for key, _label in ADDITIONAL_PERMS}

    row = (await db.execute(
        select(RoleAdditionalPermission).where(RoleAdditionalPermission.role_name == role_name)
    )).scalar_one_or_none()
    if row:
        for key, val in values.items():
            setattr(row, key, val)
        row.updated_by = current_user.username
    else:
        db.add(RoleAdditionalPermission(role_name=role_name, updated_by=current_user.username, **values))

    # Default landing page (2026-11-15, Pankaj): only a page the role can open
    if form.get("landing_present"):
        from services import landing as _landing
        _res = await _landing.save(db, role_name, (form.get("landing_page") or "").strip(), current_user.username)
        if _res and _res[0] != _res[1]:
            from services.audit_engine import audit as _audit
            await _audit(db, user=current_user, action="LANDING_PAGE_SAVED", table_name="app_settings",
                         record_id=("landing_page_" + role_name)[:50], old_value={"url": _res[0]},
                         new_value={"url": _res[1]}, request=request)

    # Activity Board Cards (2026-11-15, Pankaj): which cards the role sees
    if form.get("ab_cards_present") and role_name != "admin":
        from services.ab_cards import AB_KEYS, save_role_cards
        old_cards, new_cards = await save_role_cards(
            db, role_name, [k for k in AB_KEYS if f"ab_card_{k}" in form], current_user.username)
        if old_cards != new_cards:
            from services.audit_engine import audit as _audit
            await _audit(db, user=current_user, action="AB_CARDS_SAVED", table_name="app_settings",
                         record_id=("ab_cards_" + role_name)[:50], old_value={"cards": old_cards},
                         new_value={"cards": new_cards}, request=request)

    await db.commit()

    # Preserve can_view_pricing / can_set_price — this form doesn't include them
    # (that's the separate Pricing Visibility tab), so re-read it from the
    # row rather than defaulting it back to True on every save here.
    refreshed = (await db.execute(
        select(RoleAdditionalPermission).where(RoleAdditionalPermission.role_name == role_name)
    )).scalar_one()
    set_cached_additional_perms(role_name, {
        **{key.removeprefix("can_"): val for key, val in values.items()},
        "view_pricing": refreshed.can_view_pricing,
        # Same for Set Price (also on the Pricing Visibility tab).
        "set_price": True if refreshed.can_set_price is None else bool(refreshed.can_set_price),
    })

    return RedirectResponse(
        url=f"/admin/master?main_tab=additional_permissions&role={role_name}&success=Additional+permissions+saved+for+{role_name}",
        status_code=302,
    )


# (Pricing Visibility tab save route removed 2026-10-26 — merged into the
# Permission Matrix Pricing tick; see main._merge_pricing_visibility_once.)


@router.post("/permissions/save-sub-admin")
async def save_sub_admin_permissions(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(real_admin),
):
    """Sub Admin Role tab (item 7): save the enable-matrix for the fixed
    'sub_admin' role across SUB_ADMIN_MODULES (regular modules + the admin-only
    surfaces). Hardwired to role_name='sub_admin' — this tab never touches any
    other role. Replaces existing rows, same as the general matrix save."""
    form = await request.form()

    await db.execute(delete(RoleModulePermission).where(RoleModulePermission.role_name == SUB_ADMIN_ROLE))

    new_perms: dict = {}
    for mod_key, _mod_label in SUB_ADMIN_MODULES:
        can_enable = f"perm_{mod_key}_can_enable" in form
        db.add(RoleModulePermission(
            role_name  = SUB_ADMIN_ROLE,
            module     = mod_key,
            can_enable = can_enable,
            can_add    = can_enable,
            can_edit   = can_enable,
            can_upload = can_enable,
            can_delete  = can_enable,
            can_pricing = can_enable,
            can_pricing_add = can_enable,
            can_pricing_export = can_enable,
            can_export  = can_enable,
            can_dashboard = can_enable,
            updated_by = current_user.username,
        ))
        new_perms[mod_key] = {
            "enable": can_enable, "add": can_enable,
            "edit":   can_enable, "upload": can_enable,
            "delete": can_enable, "pricing": can_enable,
            "pricing_add": can_enable, "pricing_export": can_enable,
            "export": can_enable, "dashboard": can_enable,
        }

    await db.commit()
    set_cached_perms(SUB_ADMIN_ROLE, new_perms)

    return RedirectResponse(
        url="/admin/master?main_tab=sub_admin&success=Sub+Admin+Role+permissions+saved",
        status_code=302,
    )


@router.post("/permissions/add-role")
async def add_custom_role(
    request: Request,
    role_name: str = Form(...),
    display_name: str = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(real_admin),
):
    """Create a new custom role."""
    # Sanitise role_name to snake_case
    import re
    clean = re.sub(r"[^a-z0-9_]", "_", role_name.strip().lower())
    if not clean:
        return RedirectResponse(url="/admin/master?main_tab=permissions&error=Invalid+role+name", status_code=302)

    if clean in {r.value for r in UserRole}:
        return RedirectResponse(url=f"/admin/master?main_tab=permissions&error=Role+{clean}+already+exists", status_code=302)

    existing = (await db.execute(select(CustomRole).where(CustomRole.role_name == clean))).scalar_one_or_none()
    if existing:
        return RedirectResponse(url=f"/admin/master?main_tab=permissions&error=Role+{clean}+already+exists", status_code=302)

    db.add(CustomRole(role_name=clean, display_name=display_name.strip(), created_by=current_user.username))
    await db.commit()
    return RedirectResponse(
        url=f"/admin/master?main_tab=permissions&role={clean}&success=Role+{clean}+created",
        status_code=302,
    )


@router.post("/permissions/edit-role/{role_id}")
async def edit_custom_role(
    request: Request,
    role_id: str,
    role_name: str = Form(...),
    display_name: str = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(real_admin),
):
    """Rename a custom role's slug and/or display name. Cascades the slug
    change to RoleModulePermission rows and any User accounts on that role,
    and re-keys the in-memory permission cache. Built-in roles (UserRole
    enum members) are not stored in CustomRole and cannot be edited here."""
    import re
    custom_role = (await db.execute(select(CustomRole).where(CustomRole.id == role_id))).scalar_one_or_none()
    if not custom_role:
        return RedirectResponse(url="/admin/master?main_tab=permissions&error=Role+not+found", status_code=302)

    old_name = custom_role.role_name
    clean = re.sub(r"[^a-z0-9_]", "_", role_name.strip().lower())
    if not clean:
        return RedirectResponse(url="/admin/master?main_tab=permissions&error=Invalid+role+name", status_code=302)

    if clean != old_name:
        if clean in {r.value for r in UserRole}:
            return RedirectResponse(url=f"/admin/master?main_tab=permissions&error=Role+{clean}+already+exists", status_code=302)
        dupe = (await db.execute(
            select(CustomRole).where(CustomRole.role_name == clean, CustomRole.id != role_id)
        )).scalar_one_or_none()
        if dupe:
            return RedirectResponse(url=f"/admin/master?main_tab=permissions&error=Role+{clean}+already+exists", status_code=302)

    custom_role.role_name = clean
    custom_role.display_name = display_name.strip()

    if clean != old_name:
        # Cascade the slug rename to permission rows and any assigned users.
        await db.execute(
            update(RoleModulePermission).where(RoleModulePermission.role_name == old_name).values(role_name=clean)
        )
        await db.execute(update(User).where(User.role == old_name).values(role=clean))
        if old_name in _PERM_CACHE:
            _PERM_CACHE[clean] = _PERM_CACHE.pop(old_name)

    await db.commit()
    return RedirectResponse(
        url=f"/admin/master?main_tab=permissions&role={clean}&success=Role+updated",
        status_code=302,
    )


async def load_all_permissions_to_cache(db: AsyncSession) -> None:
    """Called on startup to warm the permission cache from DB."""
    rows = (await db.execute(select(RoleModulePermission))).scalars().all()
    tmp: dict = {}
    for r in rows:
        tmp.setdefault(r.role_name, {})[r.module] = {
            "enable": r.can_enable, "add": r.can_add,
            "edit":   r.can_edit,   "upload": r.can_upload,
            "delete": r.can_delete, "pricing": r.can_pricing,
            "pricing_add": r.can_pricing_add, "pricing_export": r.can_pricing_export,
            "export": r.can_export, "dashboard": r.can_dashboard,
        }
    _PERM_CACHE.clear()
    _PERM_CACHE.update(tmp)

    additional_rows = (await db.execute(select(RoleAdditionalPermission))).scalars().all()
    tmp_add: dict = {}
    for r in additional_rows:
        tmp_add[r.role_name] = {
            **{key.removeprefix("can_"): getattr(r, key) for key, _label in ADDITIONAL_PERMS},
            "view_pricing": r.can_view_pricing,
            "set_price": True if r.can_set_price is None else bool(r.can_set_price),
        }
    _ADDITIONAL_PERM_CACHE.clear()
    _ADDITIONAL_PERM_CACHE.update(tmp_add)


def _wl_short() -> str:
    from services import whitelabel
    return whitelabel.current()["short_name"]
