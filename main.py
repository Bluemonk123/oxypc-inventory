import asyncio
import sys
import os
import webbrowser
import threading
import time
import logging
import traceback as _tb

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from templates_config import Jinja2Templates   # old + new TemplateResponse style (B8)
from utils.fastapi_compat import apply as _fastapi_compat
_fastapi_compat()   # empty form text stays "" on every FastAPI version (B8)
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from sqlalchemy.exc import ProgrammingError, DataError, DBAPIError
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from limiter import limiter

from config import APP_HOST, APP_PORT, APP_NAME, write_default_config, ALLOWED_ORIGINS

# Debug mode — set OXYPC_DEBUG=1 to show full exception detail in error pages (LAN dev only)
DEBUG = os.environ.get("OXYPC_DEBUG", "0") == "1"

# Write default config on first run
if not os.path.exists(os.path.join(os.path.dirname(__file__), "config.ini")):
    write_default_config()

# API docs (Data Security Checklist C3, 2026-11-29): /docs, /redoc and
# /openapi.json are off unless OXYPC_API_DOCS=1 (a ready map of every route
# for an attacker). Set it on a dev machine when the docs are needed.
_API_DOCS = os.environ.get("OXYPC_API_DOCS", "0").strip().lower() in ("1", "true", "yes")
# Form size limits (2026-12-01): Starlette reads at most 1,000 fields per form,
# so a bulk action on more than ~1,000 ticked tags (one field per tag) failed
# with "400 Too many fields" — e.g. All Inventory > Customise > Stage on 3,500
# tags. Raised for every form: FastAPI's own Form parsing AND the direct
# request.form() calls (the CSRF check included).
FORM_MAX_FIELDS = 200_000
FORM_MAX_PART_SIZE = 16 * 1024 * 1024     # one text field (e.g. a joined tag list)
from starlette.requests import Request as _StarletteRequest
_orig_request_form = _StarletteRequest.form


def _roomy_form(self, *, max_files=1000, max_fields=FORM_MAX_FIELDS, max_part_size=FORM_MAX_PART_SIZE):
    return _orig_request_form(self, max_files=max_files, max_fields=max(max_fields, FORM_MAX_FIELDS),
                              max_part_size=max(max_part_size, FORM_MAX_PART_SIZE))


_StarletteRequest.form = _roomy_form

app = FastAPI(title=APP_NAME, version="1.0.0",
              docs_url="/docs" if _API_DOCS else None,
              redoc_url="/redoc" if _API_DOCS else None,
              openapi_url="/openapi.json" if _API_DOCS else None)

# Rate limiting — global default: 100/min per IP; login is overridden to 5/min
app.state.limiter = limiter
app.add_middleware(SlowAPIMiddleware)
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

from fastapi.middleware.gzip import GZipMiddleware
app.add_middleware(GZipMiddleware, minimum_size=1000)

# ── CORS — ecosystem apps (Customer Portal, AI Layer, ESG, Finance) ───────────
from fastapi.middleware.cors import CORSMiddleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-CSRF-Token"],
    expose_headers=["X-Total-Count"],
    max_age=600,
)

# ── HTTPS redirect — Railway terminates SSL at the edge and sets
# Upgrade plain-HTTP requests to HTTPS behind Railway's proxy.
#
# uvicorn runs with proxy_headers=True (see uvicorn.run below), so request.url.scheme
# already reflects the real client scheme from X-Forwarded-Proto. We redirect off that
# normalized value, NOT the raw header — the previous version compared the raw header
# `== "http"`, which loops forever when a proxy hop presents a comma-joined or bare
# "http" value on an already-HTTPS request (the cause of ERR_TOO_MANY_REDIRECTS).
#
# Loop-safety: we only redirect when the resolved scheme is exactly "http", so the
# redirected HTTPS request (scheme "https") never redirects again. /health is exempt
# so Railway's health check is never bounced. 307 keeps method/body and is not cached.
# Hide External Partner Test tags / lots, trashed and inactive tags from every
# page and export (2026-11-27, Pankaj) — see utils/hidden_tags.py for the
# rule and which sections still see everything.
from utils.hidden_tags import hide_for_request as _hide_for_request, set_hide as _set_hide, reset_hide as _reset_hide


@app.middleware("http")
async def _hidden_tags_mode(request: Request, call_next):
    _tok = _set_hide(_hide_for_request(request.method, request.url.path))
    try:
        return await call_next(request)
    finally:
        _reset_hide(_tok)


@app.middleware("http")
async def _force_https(request: Request, call_next):
    # Only a proxy in front of us sets X-Forwarded-Proto; when it is absent (local dev,
    # direct connection) we do nothing, exactly as before. When present, we redirect off
    # its FIRST token — never a bare `== "http"` on the whole header — so a comma-joined
    # multi-hop value like "https,http" resolves to "https" and is passed straight through.
    # That is the fix for the intermittent ERR_TOO_MANY_REDIRECTS: an already-HTTPS request
    # can never bounce again. /health is exempt so Railway's health check is never redirected.
    xfp = request.headers.get("x-forwarded-proto")
    if xfp:
        proto = xfp.split(",")[0].strip().lower()
        if proto == "http" and request.url.path != "/health":
            return RedirectResponse(url=str(request.url.replace(scheme="https")),
                                    status_code=307)
    return await call_next(request)


# ── Never let a browser hold a stale PAGE across a deploy ─────────────────────
# TemplateResponse sends no Cache-Control, no ETag and no Last-Modified, so what
# a browser does with a rendered page is left to its heuristics — and the answer
# differs by browser, by whether the page was reached by link, reload, or the
# back button, and by whether bfcache kept the whole document alive. The visible
# symptom is always the same and always looks like a failed deploy: the code is
# live on the server, and the user is looking at yesterday's form.
#
# no-store (not no-cache) because there is nothing worth revalidating: every
# page here is per-user, permission-filtered and built from live inventory. It
# also keeps a logged-in page out of the back button after logout on a shared
# floor machine.
#
# /static is deliberately untouched: CSS/JS/vendor bundles SHOULD stay cached,
# and they are already cache-busted by the ?v=ASSET_VERSION stamp that
# templates_config.py derives from asset mtime. An explicit Cache-Control set
# by a route (a file download, an export) wins over this default.
# Per-module Add / Bulk Upload / Edit / Delete / Pricing gate (2026-10-25)
# — see auth/action_guard.py and auth/route_actions.py.
from auth.action_guard import action_permission_middleware as _action_perm_mw
app.middleware("http")(_action_perm_mw)
# Idle logout after 12 hours without activity (Data Security Checklist E3, 2026-11-29; 12 h since 2026-12-07).
# Added after the guard so it runs first: an idle session is sent to login
# before anything else looks at the request.
from utils.idle_session import idle_middleware as _idle_mw
app.middleware("http")(_idle_mw)


# ── Security headers (Data Security Checklist E1 / C9 / C1, 2026-11-29) ──────
# Added to every response unless a route already set its own. The browser
# security policy (CSP) is set by utils/csp.py with a per-request nonce, and
# HSTS + Secure cookies on HTTPS by utils/https_hardening.py (both 2026-12-05).
_HSTS = os.environ.get("OXYPC_HSTS", "0").strip().lower() in ("1", "true", "yes")
_SECURITY_HEADERS = {
    "X-Frame-Options": "SAMEORIGIN",              # our own pages may frame each other (QC report, previews)
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(self), microphone=(), geolocation=(self)",
    # Content-Security-Policy (+ -Report-Only) come from utils/csp.py (per-request
    # nonce, script-src enforced; C9, 2026-12-05) — registered at the end of this block.
}


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    resp = await call_next(request)
    for k, v in _SECURITY_HEADERS.items():
        if k not in resp.headers:          # a route that sets its own header keeps it
            resp.headers[k] = v
    if _HSTS and request.url.scheme == "https":
        resp.headers.setdefault("Strict-Transport-Security", "max-age=15552000")
    return resp


@app.middleware("http")
async def _no_store_pages(request: Request, call_next):
    resp = await call_next(request)
    if request.url.path.startswith("/static"):
        return resp
    if resp.headers.get("cache-control"):
        return resp
    if resp.headers.get("content-type", "").split(";")[0].strip() == "text/html":
        resp.headers["Cache-Control"] = "no-store"
    return resp


# ── Global export format (2026-11-04) ────────────────────────────────────────
# Every CSV / Excel download is normalised once here: dates YYYY-MM-DD (no
# time; real date cells in Excel), amounts as plain numbers — see
# utils/export_format.py. Registered after GZip, so it runs outside it and may
# see a gzip body; that is unpacked, normalised and sent uncompressed.
# A route can opt out with the response header X-Export-Raw: 1.
_EXPORT_MAX_BYTES = 25 * 1024 * 1024


@app.middleware("http")
async def _export_format(request: Request, call_next):
    resp = await call_next(request)
    from utils.export_format import export_kind, normalize_export
    kind = export_kind(resp.headers.get("content-type", ""), resp.headers.get("content-disposition", ""))
    if not kind or resp.headers.get("x-export-raw"):
        return resp
    body = b"".join([chunk async for chunk in resp.body_iterator])
    headers = {k: v for k, v in resp.headers.items() if k.lower() not in ("content-length", "content-encoding")}
    try:
        # In a thread (2026-12-14): re-reading a big Excel file here used to
        # block the single worker, so the whole app looked OFFLINE meanwhile.
        # Done in a separate process (utils/offload.py) so other users are not kept waiting.
        from utils.offload import run_cpu
        raw = body
        if resp.headers.get("content-encoding", "").lower() == "gzip":
            import gzip
            raw = await asyncio.to_thread(gzip.decompress, body)
        new = await run_cpu("normalize_export", kind, raw) if len(raw) <= _EXPORT_MAX_BYTES else raw
    except Exception as exc:                       # never break a download over formatting
        logging.getLogger("oxypc.errors").error("export format skipped for %s: %s", request.url.path, exc)
        return Response(body, status_code=resp.status_code, headers=dict(resp.headers))
    return Response(new, status_code=resp.status_code, headers=headers)


# ── Upload floor + HTTPS hardening (Data Security Checklist A6 / A11 / C1 / E1, 2026-12-05) ──
# Registered last, so they wrap everything above: every upload is size/type
# checked before any route sees it (utils/upload_guard.py), and on HTTPS every
# cookie gets Secure and the response gets HSTS (utils/https_hardening.py).
from utils.upload_guard import UploadGuard
from utils.https_hardening import HttpsHardening
from utils.csp import CspNonceMiddleware
app.add_middleware(UploadGuard)
app.add_middleware(CspNonceMiddleware)
app.add_middleware(HttpsHardening)


# ── Error logger (writes to errors.log next to main.py) ───────────────────────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_err_logger = logging.getLogger("oxypc.errors")
_err_logger.setLevel(logging.ERROR)
# Kept across restarts/deploys, one file per day (utils/error_log.py, 2026-12-15).
from logging.handlers import TimedRotatingFileHandler
from utils.error_log import log_dir as _log_dir, KEEP_DAYS as _LOG_DAYS
_err_handler = TimedRotatingFileHandler(os.path.join(_log_dir(), "errors.log"), when="midnight",
                                        backupCount=_LOG_DAYS, encoding="utf-8")
_err_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
_err_logger.addHandler(_err_handler)
if not logging.getLogger().handlers:          # also echo to console if no root handler
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(message)s")

# Static files
app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    """No favicon asset yet — respond 204 instead of letting the browser's
    automatic /favicon.ico request 404 (noise in logs, no functional impact)."""
    from fastapi import Response
    return Response(status_code=204)

# Uploads directory — CRM file attachments (product records, etc.)
_uploads_dir = os.path.join(BASE_DIR, "uploads")
os.makedirs(os.path.join(_uploads_dir, "crm"), exist_ok=True)
# Login required for every uploaded file (KYC documents etc.) — 2026-11-29
from utils.protected_uploads import ProtectedUploads
app.mount("/uploads", ProtectedUploads(directory=_uploads_dir), name="uploads")
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))
from services import whitelabel as _wl_env   # error.html reads {{ brand.… }} (White-label, 2026-12-12)
templates.env.globals["site_brand"] = _wl_env.Brand()
from services.system_colors import print_css as _sc_print_css   # noqa: E402 — system colours for printed / standalone pages (2026-12-13)
templates.env.globals["system_colors_print_css"] = _sc_print_css
templates.env.globals.setdefault("system_colors_css", __import__("services.system_colors", fromlist=["css"]).css)
templates.env.filters["brand"] = _wl_env.text

# Import and include all routers
from routers.health import router as health_router
from routers.auth import router as auth_router
from routers.dashboard import router as dashboard_router
from routers.fieldops import router as fieldops_router
from routers.admin import router as admin_router
from routers.iqc import router as iqc_router
from routers.stock import router as stock_router
from routers.repair import router as repair_router
from routers.qc import router as qc_router
from routers.sales import router as sales_router
from routers.spare_parts import router as spare_parts_router
from routers.reports import router as reports_router
from routers.master import router as master_router
import models.role_permissions  # ensures tables are in Base.metadata for db_validator
import models.ticket  # ensures tickets table is created on startup
import services.repair_location  # noqa: F401  repair stages -> TRC Floor location (2026-10-31)
import services.showroom_rule  # noqa: F401  move to Showroom -> Ready to Sale / Scrap grade (2026-12-06)
import services.pna_autoclear  # noqa: F401  PNA clears once the repair is past (2026-11-22)
import services.stage_wo_autoclose  # noqa: F401  leaving a stage closes its WorkIDs (2026-12-04)
import services.iqc_snapshot  # noqa: F401  NEW / SOLD IQC copies (2026-11-22)
import services.notes_history  # noqa: F401  every note kept as history (2026-11-23)
import services.email_notify as _email_notify   # every notification also emailed (2026-11-09)
_email_notify.install()
from routers.bulk_upload import router as bulk_upload_router
from routers.cosmetic import router as cosmetic_router
from routers.workid_status import router as workid_status_router
from routers.scrap import router as scrap_router
from routers.scrap_for_sale import router as scrap_for_sale_router
import models.scrap_for_sale  # ensure scrap_for_sale table is in Base.metadata
import models.scrap_sale  # ensure scrap_sales / scrap_sale_items tables are in Base.metadata
from routers.devices import router as devices_router
from routers.transfers import router as transfers_router
from routers.part_requests import router as part_requests_router
from routers.dispatch import router as dispatch_router
from routers.model_requests import router as model_requests_router
from routers.model_requested import router as model_requested_router
import models.model_requests  # ensure model_requests table is in Base.metadata
from routers.attendance import router as attendance_router
from routers.attendance_group_config import router as attendance_group_config_router
from routers.telesales_dashboard import router as telesales_dashboard_router
from routers.dealers import router as dealers_router
from routers.telecalling import router as telecalling_router
from routers.m_telecalling import router as m_telecalling_router
# WhatsApp integration removed — router import disabled (unhooked, file left on disk)
# from routers.whatsapp import router as whatsapp_router
from routers.grn import router as grn_router
from routers.entity_movement import router as entity_movement_router
from routers.part_estimation import router as part_estimation_router
from routers.rentals import router as rentals_router
from routers.pre_sale_iqc import router as pre_sale_iqc_router
from routers.sales_coordinator import router as sales_coordinator_router
from routers.telecaller_leads import router as telecaller_leads_router
from routers.telecaller_end_users import router as telecaller_end_users_router
from routers.line_item_master import router as line_item_master_router
from routers.model_cards import router as model_cards_router
from routers.system_health import router as system_health_router, record_startup as _record_schema_startup
from routers.extended_warranty import router as extended_warranty_router
from routers.parts_grn import router as parts_grn_router
import models.parts_grn  # ensure parts_grn tables are in Base.metadata
import models.company  # ensure companies table is in Base.metadata
from routers.procure_dashboard import router as procure_dashboard_router
from routers.stage_control import router as stage_control_router
from routers.market import router as market_router
from routers.inventory_location import router as inventory_location_router
from routers.physical_audits import router as physical_audits_router
from routers.block_tags import router as block_tags_router
from routers.product_master import router as product_master_router
import models.product_master  # ensure Product Master tables are in Base.metadata
from routers.stress_api import router as stress_api_router
from routers.iqc_api import router as iqc_api_router
from routers.qa_uat import router as qa_uat_router
from routers.crm_dashboard import router as crm_dashboard_router
from routers.crm_contacts import router as crm_contacts_router
from routers.activity_board import router as activity_board_router   # Activity Board (2026-11-06)
from routers.crm_sourcing import router as crm_sourcing_router
from routers.crm_sales import router as crm_sales_router
from routers.crm_quotes import router as crm_quotes_router
from routers.crm_sales_orders import router as crm_sales_orders_router
from routers.crm_activities import router as crm_activities_router
from routers.crm_price_matrix import router as crm_price_matrix_router
from routers.invoices import router as invoices_router
from routers.gate_pass import router as gate_pass_router
from routers.part_sales import router as part_sales_router
from routers.partner_payments import router as partner_payments_router
from routers.crm_purchase_orders import router as crm_purchase_orders_router
from routers.crm_pickups import router as crm_pickups_router   # Pickup Process (2026-11-11)
from routers.deals import router as deals_router
from routers.accounts import router as accounts_router
from routers.crm_reports import router as crm_reports_router
from routers.crm_assign_leads import router as crm_assign_leads_router
from routers.assign_dealer_leads import router as assign_dealer_leads_router
from routers.tickets import router as tickets_router
from routers.ticket_board import router as ticket_board_router   # Ticket Board (2026-11-13)
from routers.settings import router as settings_router
from routers.trash import router as trash_router
from routers.notifications import router as notifications_router
from routers.reminders import router as reminders_router   # Overdue & Pending alarm (2026-12-11)
from routers.manuals import router as manuals_router
from routers.landing_pages import router as landing_pages_router
from routers.company_settings import router as company_settings_router
from routers.terms_conditions import router as terms_conditions_router
from routers.dealer_quotations import router as dealer_quotations_router
from routers.quotations_list import router as quotations_list_router
from routers.sidebar_config import router as sidebar_config_router
from routers.extra_settings import router as extra_settings_router  # Extra Settings (2026-11-16)
from routers.buckets import router as buckets_router
from routers.partner_portal import router as partner_portal_router
from routers.partner_admin import router as partner_admin_router
from routers.care_api import router as care_api_router
from routers.care_internal import router as care_internal_router
from routers.care_admin import router as care_admin_router
from routers.api import router as api_router
from routers.api_v1 import router as api_v1_router
from services.event_bus import subscribe, EventType
from services.webhook_dispatcher import handle_event

app.include_router(api_v1_router)
app.include_router(api_router)
app.include_router(health_router)
app.include_router(auth_router)
app.include_router(dashboard_router)
app.include_router(fieldops_router)
app.include_router(admin_router)
app.include_router(iqc_router)
app.include_router(stock_router)
app.include_router(repair_router)
app.include_router(qc_router)
app.include_router(sales_router)
app.include_router(spare_parts_router)
app.include_router(reports_router)
app.include_router(master_router)
app.include_router(bulk_upload_router)
app.include_router(cosmetic_router)
app.include_router(workid_status_router)
app.include_router(scrap_router)
app.include_router(scrap_for_sale_router)
app.include_router(devices_router)
app.include_router(transfers_router)
app.include_router(part_requests_router)
app.include_router(dispatch_router)
app.include_router(model_requests_router)
app.include_router(model_requested_router)
app.include_router(attendance_router)
app.include_router(attendance_group_config_router)
app.include_router(telesales_dashboard_router)
app.include_router(dealers_router)
app.include_router(telecalling_router)
app.include_router(m_telecalling_router)
# WhatsApp integration removed — router registration disabled (routes unreachable)
# app.include_router(whatsapp_router)
app.include_router(grn_router)
app.include_router(entity_movement_router)
app.include_router(part_estimation_router)
app.include_router(rentals_router)
app.include_router(pre_sale_iqc_router)
app.include_router(sales_coordinator_router)   # Sales Coordinator (2026-11-14)
app.include_router(telecaller_leads_router)    # Telecaller Lead (2026-12-09)
app.include_router(telecaller_end_users_router)    # Telecaller End Users (2026-12-11)
app.include_router(line_item_master_router)    # Line Item Master (2026-12-09)
app.include_router(model_cards_router)   # Model cards (2026-11-18)
app.include_router(system_health_router)   # /admin/system/health (2026-10-22)
from routers.notes_history import router as notes_history_router
from routers.complaints import router as complaints_router
app.include_router(complaints_router)      # top-bar Complaint button (2026-12-23)
app.include_router(notes_history_router)   # /notes-history (2026-11-23)
app.include_router(extended_warranty_router)
from routers.parts_master import router as parts_master_router
app.include_router(parts_master_router)   # parts dropdown cards on Parts GRN (2026-11-23)
app.include_router(parts_grn_router)
app.include_router(stage_control_router)
app.include_router(market_router)
app.include_router(inventory_location_router)
app.include_router(physical_audits_router)
app.include_router(block_tags_router)
app.include_router(product_master_router)
app.include_router(iqc_api_router)
app.include_router(qa_uat_router)
app.include_router(crm_dashboard_router)
app.include_router(crm_contacts_router)
app.include_router(activity_board_router)
app.include_router(crm_sourcing_router)
app.include_router(crm_sales_router)
app.include_router(crm_quotes_router)
app.include_router(crm_sales_orders_router)
app.include_router(crm_activities_router)
app.include_router(crm_price_matrix_router)
app.include_router(invoices_router)
app.include_router(gate_pass_router)
app.include_router(part_sales_router)
app.include_router(partner_payments_router)
app.include_router(crm_purchase_orders_router)
app.include_router(crm_pickups_router)
app.include_router(deals_router)
app.include_router(accounts_router)
app.include_router(crm_reports_router)
app.include_router(crm_assign_leads_router)
app.include_router(assign_dealer_leads_router)
app.include_router(tickets_router)
app.include_router(ticket_board_router)
from routers.software_terms import router as software_terms_router   # Software Terms (2026-11-29)
app.include_router(software_terms_router)
from routers.date_reminders import router as date_reminders_router   # Date reminders (2026-12-08)
app.include_router(date_reminders_router)
from routers.assistant import router as assistant_router   # OxyPC Assistant chatbot (2026-12-08)
app.include_router(assistant_router)
from routers.whitelabel import router as whitelabel_router   # White-label Settings (2026-12-12)
app.include_router(whitelabel_router)
from routers.feature_intro import router as feature_intro_router   # Feature Intro Modal (2026-12-08)
app.include_router(feature_intro_router)
from routers.pwa import router as pwa_router   # installable app / PWA (2026-12-09)
app.include_router(pwa_router)
app.include_router(settings_router)
app.include_router(trash_router)
app.include_router(notifications_router)
app.include_router(reminders_router)
app.include_router(manuals_router)
app.include_router(landing_pages_router)
app.include_router(company_settings_router)
app.include_router(procure_dashboard_router)
app.include_router(terms_conditions_router)
app.include_router(dealer_quotations_router)
app.include_router(quotations_list_router)
app.include_router(sidebar_config_router)
app.include_router(extra_settings_router)
app.include_router(stress_api_router)
app.include_router(buckets_router)
app.include_router(partner_portal_router)
app.include_router(partner_admin_router)
app.include_router(care_api_router)
app.include_router(care_internal_router)
app.include_router(care_admin_router)


# ── Error UI: per-code message + solution, JSON for API/AJAX else HTML modal ──
_ERROR_INFO = {
    400: ("Bad Request", "The request was invalid or some fields were missing/incorrect.",
          "Go back, check the values you entered, and try again."),
    401: ("Not Signed In", "Your session expired or you are not logged in.",
          "Log in again to continue."),
    403: ("Access Denied", "You don't have permission to open this page or action.",
          "Ask an admin to enable it for your role in Master Data → Module Permissions, or go back."),
    404: ("Not Found", "The page or record you requested doesn't exist or was moved.",
          "Check the link, or go back and pick a valid item."),
    405: ("Action Not Allowed", "This action isn't allowed on this page.",
          "Go back and use the buttons/links provided on the page."),
    422: ("Invalid Input", "Some values weren't in the expected format.",
          "Correct the highlighted fields and submit again."),
    429: ("Too Many Requests", "You've sent too many requests in a short time.",
          "Wait a minute, then try again."),
    500: ("Something Went Wrong", "An unexpected error occurred on the server.",
          "Try again. If it keeps happening, note what you were doing and inform the admin."),
}


def _wants_json(request: Request) -> bool:
    """API / AJAX callers get JSON, not the HTML error modal."""
    p = request.url.path or ""
    if "/api/" in p:
        return True
    if any(p.endswith(s) for s in ("/usb-import", "/exists", "/brief")) \
       or any(s in p for s in ("/qr-poll", "/status-poll", "/sync-status",
                               "/groups/messages", "/groups/analytics", "/lookup")):
        return True
    accept = request.headers.get("accept", "")
    if "application/json" in accept and "text/html" not in accept:
        return True
    return request.headers.get("x-requested-with", "").lower() == "xmlhttprequest"


def _render_error(request: Request, code: int, message: str = None, detail: str = None):
    title, default_msg, solution = _ERROR_INFO.get(
        code, ("Error", "An error occurred.", "Go back and try again."))
    msg = message or default_msg
    if _wants_json(request):
        return JSONResponse({"error": msg, "code": code, "solution": solution}, status_code=code)
    return templates.TemplateResponse("error.html", {
        "request": request, "code": code, "title": title,
        "message": msg, "solution": solution, "detail": detail,
    }, status_code=code)


# Exception handlers
# 303 See Other, NOT RedirectResponse's 307 default. 307 preserves the request
# method, so a failed CSRF check on POST /auth/logout re-sent the request as
# POST /auth/login — which fails the same check and redirects again, forever
# (ERR_TOO_MANY_REDIRECTS on the login page). 303 forces the browser to GET the
# login page, which is the only sane destination for an auth bounce anyway.
@app.exception_handler(302)
async def redirect_handler(request: Request, exc):
    resp = RedirectResponse(url=exc.headers.get("Location", "/auth/login"),
                            status_code=303)
    resp.headers["Cache-Control"] = "no-store"  # never let a browser cache an auth redirect
    if (exc.headers or {}).get("Set-Cookie"):   # deactivated user: session cookie cleared (2026-12-01)
        resp.headers["Set-Cookie"] = exc.headers["Set-Cookie"]
    return resp


@app.exception_handler(403)
async def forbidden_handler(request: Request, exc):
    return _render_error(request, 403)


@app.exception_handler(404)
async def not_found_handler(request: Request, exc):
    return _render_error(request, 404)


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    """Catch-all for any HTTPException status not handled above (400/401/405/409/…)."""
    code = exc.status_code or 500
    if code in (301, 302, 307, 308):
        # 303 for the same reason as the handler above: a method-preserving
        # redirect on a POST can bounce between two routes that both reject it.
        resp = RedirectResponse(url=(exc.headers or {}).get("Location", "/auth/login"),
                                status_code=303)
        resp.headers["Cache-Control"] = "no-store"
        if (exc.headers or {}).get("Set-Cookie"):   # e.g. deactivated user: session cookie cleared
            resp.headers["Set-Cookie"] = exc.headers["Set-Cookie"]
        return resp
    # A gateway-class failure on the login page means the backend behind us is
    # unhealthy (database unreachable, dependency down). An error card telling
    # the user to "wait a minute" on a LOGIN page is a dead end — they cannot get
    # in and there is nothing on the page to retry. Send them to the site root,
    # which re-enters the normal routing once the backend recovers.
    # Note: this only catches gateway errors OUR app raises. A 502 emitted by the
    # platform edge while the app itself is down never reaches this code.
    if code in (502, 503, 504) and request.url.path.startswith("/auth/login"):
        resp = RedirectResponse(url="/", status_code=302)
        resp.headers["Cache-Control"] = "no-store"
        return resp
    detail_msg = exc.detail if isinstance(exc.detail, str) and exc.detail.strip() else None
    try:
        import http as _http
        generic_phrase = _http.HTTPStatus(code).phrase
    except Exception:
        generic_phrase = None
    # Show the developer-supplied detail as the message only if it's not the bare HTTP phrase
    message = detail_msg if (detail_msg and detail_msg != generic_phrase) else None
    return _render_error(request, code, message=message)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return _render_error(request, 400,
                         message="Some fields are missing or in the wrong format.",
                         detail=(str(exc.errors()) if DEBUG else None))


def _log_unhandled(request: Request, exc: Exception, status: int) -> None:
    """Print and file-log a full traceback for an unhandled error.

    The database handlers below used to return a 500 page without logging
    anything, so a DB-level failure (value too long for a column, bad enum,
    dropped connection) surfaced to the user as "500" and left no trace at all
    in the server log — nothing to diagnose from afterwards. Every path that
    ends in a 5xx logs the same way the generic handler does.
    """
    msg = (f"\n{'='*60}\n{status} {request.method} {request.url}\n"
           f"{type(exc).__name__}: {exc}\n{_tb.format_exc()}{'='*60}")
    print(msg, flush=True)
    try:
        _err_logger.error(msg)
    except Exception:
        pass


@app.exception_handler(DBAPIError)
async def db_api_error_handler(request: Request, exc: DBAPIError):
    msg = str(exc).lower()
    if ("invalid input" in msg and "uuid" in msg) or "invalid uuid" in msg:
        return _render_error(request, 404, message="The record you requested doesn't exist.")
    _log_unhandled(request, exc, 500)
    return _render_error(request, 500, message="A database error occurred.")


@app.exception_handler(ProgrammingError)
async def db_programming_error_handler(request: Request, exc: ProgrammingError):
    msg = str(exc).lower()
    if ("invalid input" in msg and "uuid" in msg) or "invalid uuid" in msg:
        return _render_error(request, 404, message="The record you requested doesn't exist.")
    _log_unhandled(request, exc, 500)
    return _render_error(request, 500, message="A database error occurred.")


@app.exception_handler(DataError)
async def db_data_error_handler(request: Request, exc: DataError):
    msg = str(exc).lower()
    if ("invalid input" in msg and "uuid" in msg) or "invalid uuid" in msg:
        return _render_error(request, 422, message="That identifier isn't in a valid format.")
    _log_unhandled(request, exc, 500)
    return _render_error(request, 500, message="A database error occurred.")


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    tb_str = _tb.format_exc()
    msg = f"\n{'='*60}\n500 {request.method} {request.url}\n{type(exc).__name__}: {exc}\n{tb_str}{'='*60}"
    # always print to console (visible in server terminal)
    print(msg, flush=True)
    # also write to log file
    try:
        _err_logger.error(msg)
    except Exception:
        pass
    return _render_error(request, 500, message="An unexpected error occurred.",
                         detail=(f"{type(exc).__name__}: {exc}" if DEBUG else None))


@app.on_event("startup")
async def startup_event():
    print(f"\n{'='*50}")
    print(f"  {APP_NAME} starting...")
    print(f"{'='*50}")
    # Data Security Checklist (2026-11-29): say so when a secret is a built-in default.
    from config import SECURITY_WARNINGS
    for _w in SECURITY_WARNINGS:
        logging.getLogger("oxypc.security").warning("[Security] %s", _w)

    # Email tab settings live in the database (2026-11-30) so they survive a
    # container rebuild; put them back into os.environ. Never blocks start-up.
    try:
        from database import AsyncSessionLocal as _ASL
        from services import email_store as _es
        async with _ASL() as _db:
            _n = await _es.load_into_env(_db)
        if _n:
            print(f"  [email] {_n} saved mailbox settings loaded")
    except Exception as _em_err:      # noqa: BLE001
        print(f"  [email] saved settings not loaded: {_em_err}")

    # ── Reliance FieldOps (standalone app at /fieldops) ───────────────────────
    # Its own database and accounts. Failures here must never stop OxyPC from
    # serving: the FieldOps routes report themselves unavailable instead.
    try:
        from fieldops_db import configured as _fo_configured, init_fieldops_db

        if _fo_configured():
            _fo = await init_fieldops_db()
            if _fo.get("created"):
                print(f"  [fieldops] accounts created: {', '.join(_fo['created'])}")
            for _note in _fo.get("notes", []):
                print(f"  [fieldops] {_note}")
            print("  [fieldops] ready at /fieldops")
        else:
            print("  [fieldops] FIELDOPS_DATABASE_URL not set — /fieldops disabled")
    except Exception as _fo_err:      # noqa: BLE001 — never block OxyPC startup
        print(f"  [fieldops] startup skipped: {_fo_err}")

    # ── Schema validation + auto-fix (MUST run before serving requests) ────────
    # Checks every ORM table/column exists in the DB, fixes what it can,
    # and raises RuntimeError (aborting startup) if anything is unfixable.
    try:
        from database import engine as _engine
        from db_validator import validate_and_fix

        _auto_fix = os.environ.get("OXYPC_AUTO_FIX", "1") == "1"
        summary = await validate_and_fix(_engine, auto_fix=_auto_fix)

        _record_schema_startup(auto_fix=_auto_fix, fixed=summary.get("fixed", []),
                               remaining=summary.get("remaining", []))
        if summary["issues_fixed"]:
            print(f"  [Schema] Auto-fixed {summary['issues_fixed']} issue(s):")
            for msg in summary["fixed"]:
                print(f"    + {msg}")
        else:
            print(f"  [Schema] OK  DB schema matches ORM models - no issues")

    except RuntimeError as exc:
        # Unrecoverable schema problem - log loudly and let uvicorn abort startup
        print(str(exc))
        raise
    except Exception as exc:
        # DB not reachable yet -warn but don't abort (connection errors surface on first request)
        print(f"  [Schema] WARNING: Could not validate schema: {exc}")
        _record_schema_startup(warning=f"{type(exc).__name__}: {str(exc)[:800]}")

    # ── Load saved application timezone ──────────────────────────────────────
    try:
        from sqlalchemy import text as _text
        from utils.timezone import set_app_timezone as _set_tz
        async with _engine.connect() as _conn:
            _row = await _conn.execute(
                _text("SELECT value FROM app_settings WHERE key='app_timezone' LIMIT 1")
            )
            _tz_row = _row.fetchone()
            if _tz_row and _tz_row[0]:
                _set_tz(_tz_row[0])
                print(f"  [Timezone] Loaded from DB: {_tz_row[0]}")
            else:
                print("  [Timezone] Using default: Asia/Kolkata (IST)")
    except Exception as _tz_exc:
        print(f"  [Timezone] Could not load from DB: {_tz_exc} — using default")

    # ── Subscribe webhook dispatcher to all event types ───────────────────────
    for _et in [
        EventType.DEVICE_REGISTERED,
        EventType.LOT_CREATED,
        EventType.QC_PASSED,
        EventType.SALE_COMPLETED,
        EventType.STAGE_MOVED,
        EventType.API_KEY_CREATED,
        EventType.API_KEY_REVOKED,
    ]:
        subscribe(_et, handle_event)
    print("  [Events] Webhook dispatcher subscribed to all event types")

    # ── Master Data linked values (2026-11-06) — own block, so a failure here
    # can never stop the permission cache below from loading ────────────────
    try:
        from database import AsyncSessionLocal as _ASLmp
        async with _ASLmp() as _sess_mp:
            await _master_parent_once(_sess_mp)
        print("  [Master] parent column + unique index ready")
    except Exception as _mpe:
        print(f"  [Master] Could not add master_data.parent / its unique index: {_mpe}")

    # ── Dealer Leads (2026-12-09): existing quotations each get a lead ─────────
    try:
        from database import AsyncSessionLocal as _ASLdl
        from services.dealer_leads import backfill_leads as _bfl
        async with _ASLdl() as _sess_dl:
            _n = await _bfl(_sess_dl)
        if _n:
            print(f"  [Leads] {_n} existing quotations given a lead")
    except Exception as _dle:
        print(f"  [Leads] Could not backfill dealer leads: {_dle}")

    # ── Warm permission cache from DB ─────────────────────────────────────────
    try:
        from routers.master import load_all_permissions_to_cache
        from database import AsyncSessionLocal as _ASL
        async with _ASL() as _sess:
            await _backfill_action_perms_once(_sess)
            await _backfill_export_perm_once(_sess)
            await _add_pricing_split_cols(_sess)
            await _merge_pricing_visibility_once(_sess)
            await _pricing_lockdown_once(_sess)
            await _pricing_add_finance_once(_sess)
            await _migrate_sourcing_stages_once(_sess)
            await _apply_account_status_once(_sess)
            await _migrate_sales_stages_once(_sess)
            await _drop_buyer_po_stage_once(_sess)
            await _backfill_quote_opportunity_once(_sess)
            await _quotations_v2_once(_sess)
            await _deal_ids_v2_once(_sess)
            await _deal_lead_stage_once(_sess)
            await _order_ids_v2_once(_sess)
            await _backfill_from_entity_once(_sess)
            await _dashboard_view_off_once(_sess)
            await _telecaller_lead_delete_admin_only_once(_sess)
            await load_all_permissions_to_cache(_sess)
        print("  [Perms] Role permission cache loaded")
    except Exception as _pe:
        print(f"  [Perms] Could not load permission cache: {_pe}")

    # ── Ensure the 'sub_admin' custom role exists (item 7) ────────────────────
    # Seeded so it shows in role dropdowns and the "Sub Admin Role" tab has a
    # target. Idempotent: skips if already present. Starts with NO permissions
    # (admin grants them via the tab), so a fresh sub_admin sees nothing extra.
    try:
        from models.role_permissions import CustomRole as _CustomRole
        from database import AsyncSessionLocal as _ASLsa
        from sqlalchemy import select as _sel_sa
        async with _ASLsa() as _sess_sa:
            _exists = (await _sess_sa.execute(
                _sel_sa(_CustomRole).where(_CustomRole.role_name == "sub_admin")
            )).scalar_one_or_none()
            if not _exists:
                _sess_sa.add(_CustomRole(role_name="sub_admin", display_name="Sub Admin",
                                         created_by="system"))
                await _sess_sa.commit()
                print("  [Perms] Seeded 'sub_admin' custom role")
    except Exception as _sae:
        print(f"  [Perms] Could not seed sub_admin role: {_sae}")

    # ── Warm Sidebar Config label cache from DB ───────────────────────────────
    try:
        from routers.sidebar_config import load_sidebar_labels_to_cache
        from database import AsyncSessionLocal as _ASL3
        async with _ASL3() as _sess3:
            await load_sidebar_labels_to_cache(_sess3)
        print("  [SidebarConfig] Custom label cache loaded")
        from services.software_terms import load_pages as _ltp
        async with _ASL3() as _sess3:
            await _ltp(_sess3)
        from services.sidebar_layout import load_alignment_to_cache
        async with _ASL3() as _sess3:
            await load_alignment_to_cache(_sess3)
        print("  [SidebarAlignment] Saved order loaded")
    except Exception as _se:
        print(f"  [SidebarConfig] Could not load label cache: {_se}")

    # ── Auto-track QA Releases for any closed-out past week ──────────────────
    # Runs on every startup (= every deploy, since this project restarts on
    # every real commit) so the QA Dashboard's release tracking never falls
    # behind reality again — see routers/qa_uat.py auto_track_releases and
    # seed_qa_backfill_jul17_sep24.py (the one-off catch-up this replaces
    # going forward). Only ever closes out a past, finished week; never
    # creates a partial release for the week still in progress.
    try:
        from routers.qa_uat import auto_track_releases
        from database import AsyncSessionLocal as _ASL7
        async with _ASL7() as _sess7:
            _new_releases = await auto_track_releases(_sess7)
        if _new_releases:
            print(f"  [QA] Auto-tracked {len(_new_releases)} release(s): {', '.join(_new_releases)}")
        else:
            print("  [QA] Release tracking up to date")
    except Exception as _qae:
        print(f"  [QA] Could not auto-track releases: {_qae}")

    # ── Weekly QA Requirements / Test Cases / Defects (2026-11-05) ───────────
    # Same idea for the other QA pages, which had stopped at 16 July: one
    # requirement per week, a test case per test file added, a defect per
    # bug fix — from qa_docs/changelog.txt + test_index.txt. See
    # services/qa_weekly.py. Idempotent; refreshes the current week.
    try:
        from services.qa_weekly import auto_track_weekly_qa
        from database import AsyncSessionLocal as _ASL8
        async with _ASL8() as _sess8:
            from services.qa_weekly import dedupe_auto_qa, refresh_auto_release_titles, record_test_results
            _dd = await dedupe_auto_qa(_sess8)          # repeats from the old numbering (2026-12-13)
            if _dd["defects"] or _dd["test_cases"]:
                print(f"  [QA] Removed repeated auto rows: {_dd['defects']} defect(s), {_dd['test_cases']} test case(s)")
            _rt = await refresh_auto_release_titles(_sess8)
            if _rt:
                print(f"  [QA] Release fix counts refreshed on {_rt} release(s)")
            _wk = await auto_track_weekly_qa(_sess8)
            _tr = await record_test_results(_sess8)    # latest automated run (2026-12-13)
            if _tr:
                print(f"  [QA] Recorded the latest automated test run on {_tr} test case(s)")
        print(f"  [QA] Weekly tracking: {_wk['requirements']} requirement(s), "
              f"{_wk['test_cases']} test case(s), {_wk['defects']} defect(s), "
              f"{_wk.get('uat', 0)} UAT scenario(s) added")
    except Exception as _qwe:
        print(f"  [QA] Could not update weekly QA tracking: {_qwe}")

    # ── Warm sidebar-footer app version from the latest Deployed QARelease ────
    try:
        from models.qa_uat import QARelease, ReleaseStatus, set_cached_app_version
        from database import AsyncSessionLocal as _ASL5
        from sqlalchemy import select as _select5
        async with _ASL5() as _sess5:
            _rel_res = await _sess5.execute(
                _select5(QARelease)
                .where(QARelease.status == ReleaseStatus.deployed)
                .order_by(QARelease.release_date.desc().nulls_last(),
                          QARelease.created_at.desc())
                .limit(1)
            )
            _latest_rel = _rel_res.scalar_one_or_none()
            if _latest_rel:
                set_cached_app_version(_latest_rel.version)
        print(f"  [AppVersion] Sidebar footer version: {_latest_rel.version if _latest_rel else '(default)'}")
    except Exception as _ave:
        print(f"  [AppVersion] Could not load latest release version: {_ave}")

    # ── Warm Landing Pages custom page-title cache from DB ────────────────────
    try:
        from routers.landing_pages import load_page_titles_to_cache
        from database import AsyncSessionLocal as _ASL4
        async with _ASL4() as _sess4:
            await load_page_titles_to_cache(_sess4)
        print("  [LandingPages] Custom page-title cache loaded")
    except Exception as _lpe:
        print(f"  [LandingPages] Could not load page-title cache: {_lpe}")

    # ── Warm Landing Pages breadcrumb-toggle cache from DB ────────────────────
    try:
        from routers.landing_pages import load_breadcrumb_settings_to_cache, breadcrumbs_off_once
        from database import AsyncSessionLocal as _ASL6
        async with _ASL6() as _sess6:
            _bc_off = await breadcrumbs_off_once(_sess6)
            if _bc_off:
                print(f"  [LandingPages] Breadcrumbs switched off (one-time): {_bc_off}")
            await load_breadcrumb_settings_to_cache(_sess6)
        print("  [LandingPages] Breadcrumb toggle cache loaded")
    except Exception as _bce:
        print(f"  [LandingPages] Could not load breadcrumb cache: {_bce}")

    # ── Product Master: one-time Dropdown Configuration backfill ─────────────
    try:
        from models.product_master import seed_pm_dropdowns_if_empty, migrate_pm_products_v2, sync_pm_from_staging_once
        from database import AsyncSessionLocal as _ASLpm
        async with _ASLpm() as _sesspm:
            await migrate_pm_products_v2(_sesspm)
            _sync = await sync_pm_from_staging_once(_sesspm)
            if _sync:
                print(f"  [ProductMaster] Staging sync: {_sync}")
            from models.product_master import renumber_skus_5digit_once
            _rn = await renumber_skus_5digit_once(_sesspm)
            if _rn:
                print(f"  [ProductMaster] {_rn} SKU(s) renumbered to 5 digits")
            _n = await seed_pm_dropdowns_if_empty(_sesspm)
            if _n:
                print(f"  [ProductMaster] Seeded {_n} Dropdown Configuration value(s)")
    except Exception as _pme:
        print(f"  [ProductMaster] Could not seed dropdowns: {_pme}")

    # ── GRN <-> Lot links: one-time backfill from grn_imports.lot_id (2026-10-21) ──
    try:
        from models.grn_import import backfill_grn_lots
        from database import AsyncSessionLocal as _ASLgl
        async with _ASLgl() as _sessgl:
            _gl = await backfill_grn_lots(_sessgl)
            if _gl:
                print(f"  [GRNLots] Backfilled {_gl} GRN-Lot link(s) from grn_imports.lot_id")
    except Exception as _gle:
        print(f"  [GRNLots] Could not backfill GRN-Lot links: {_gle}")

    # ── GRN Entity: one-time backfill of pre-existing GRNs (2026-10-21) ───────
    try:
        from models.grn_import import backfill_grn_entity_once
        from database import AsyncSessionLocal as _ASLge
        async with _ASLge() as _sessge:
            _ge = await backfill_grn_entity_once(_sessge)
            if _ge:
                print(f"  [GRNEntity] Set Entity 'OxyPC Computers' on {_ge} existing GRN(s)")
    except Exception as _gee:
        print(f"  [GRNEntity] Could not backfill GRN Entity: {_gee}")

    # ── GRN Stocked (2026-10-21): remember current matches, then one-time
    #    recovery of tags whose purchase invoice was already replaced ─────────
    try:
        from services.grn_stocked import remember_tags, recover_from_audit_once, rebuild_for_rule_once
        from database import AsyncSessionLocal as _ASLgs
        async with _ASLgs() as _sessgs:
            _rb = await rebuild_for_rule_once(_sessgs)
            if _rb is not None:
                print(f"  [GRNStocked] Rule now mapped tags (kept after ReGRN) — cleared {_rb} row(s), recounting")
            _gs = await remember_tags(_sessgs)
            await _sessgs.commit()
            _gr = await recover_from_audit_once(_sessgs)
            print(f"  [GRNStocked] {_gs} tag(s) remembered"
                  + (f", {_gr} recovered from the audit log" if _gr is not None else ""))
    except Exception as _gse:
        print(f"  [GRNStocked] Could not fill GRN Stocked: {_gse}")

    # ── Tag backfills: Zone / Location Type text + Sold tags' sale invoice (2026-10-21, one-time) ──
    try:
        from services.tag_backfills import backfill_tag_location_text_once, backfill_sold_invoice_once
        from database import AsyncSessionLocal as _ASLtb
        async with _ASLtb() as _sesstb:
            _tl = await backfill_tag_location_text_once(_sesstb)
            if _tl is not None:
                print(f"  [TagBackfill] Zone / Location Type text set on {_tl} tag(s)")
    except Exception as _tbe:
        print(f"  [TagBackfill] Could not backfill Zone / Location Type text: {_tbe}")
    try:
        from services.tag_backfills import backfill_sold_invoice_once
        from database import AsyncSessionLocal as _ASLtb2
        async with _ASLtb2() as _sesstb2:
            _si = await backfill_sold_invoice_once(_sesstb2)
            if _si is not None:
                print(f"  [TagBackfill] Sale Invoice Number set on {_si} Sold tag(s)")
    except Exception as _tbe2:
        print(f"  [TagBackfill] Could not backfill Sold tags' invoice: {_tbe2}")
    try:
        from services.tag_backfills import backfill_replacement_invoice_once
        from database import AsyncSessionLocal as _ASLtb3
        async with _ASLtb3() as _sesstb3:
            _ri = await backfill_replacement_invoice_once(_sesstb3)
            if _ri is not None:
                print(f"  [TagBackfill] Customer invoice set on {_ri} replacement tag(s)")
    except Exception as _tbe3:
        print(f"  [TagBackfill] Could not backfill replacement tags' invoice: {_tbe3}")

    # ── RAM / Storage sizes spelled "12 GB" (2026-10-19), idempotent ──────────
    try:
        from utils.size_units import space_existing_size_values
        from database import AsyncSessionLocal as _ASLsz
        async with _ASLsz() as _sesssz:
            _szc = await space_existing_size_values(_sesssz)
            if _szc:
                print(f"  [SizeUnits] Spaced RAM/Storage sizes: {_szc}")
    except Exception as _sze:
        print(f"  [SizeUnits] Could not space RAM/Storage sizes: {_sze}")

    # ── Warm Master Data dropdown-options cache from DB ───────────────────────
    try:
        from utils.master_data import refresh_master_cache, ensure_master_defaults
        from database import AsyncSessionLocal as _ASL2
        async with _ASL2() as _sess2:
            _seeded = await ensure_master_defaults(_sess2)
            from utils.master_data import ensure_india_zones   # India Zones defaults (2026-12-08)
            _seeded += await ensure_india_zones(_sess2)
            if _seeded:
                print(f"  [MasterData] Seeded {_seeded} default value(s) into empty categories")
            # Ticket Board groups (2026-11-13): Support, Development, Training, Research
            from services.ticket_board import ensure_ticket_groups
            _tg = await ensure_ticket_groups(_sess2)
            if _tg:
                print(f"  [TicketBoard] Added {_tg} ticket group(s)")
            await refresh_master_cache(_sess2)
        print("  [MasterData] Dropdown options cache loaded")
    except Exception as _me:
        print(f"  [MasterData] Could not load dropdown-options cache: {_me}")

    # ── Ticket Board (2026-11-13): old Open / Closed tickets -> new / solved ──
    try:
        from services.ticket_board import migrate_legacy_statuses
        from database import AsyncSessionLocal as _ASL3
        async with _ASL3() as _sess3:
            _tm = await migrate_legacy_statuses(_sess3)
        if _tm:
            print(f"  [TicketBoard] Moved {_tm} ticket(s) to the new statuses")
    except Exception as _te:
        print(f"  [TicketBoard] Could not move ticket statuses: {_te}")

    # ── Warm Master Data Global Visibility cache from DB ──────────────────────
    try:
        from routers.master import load_module_visibility_to_cache
        from database import AsyncSessionLocal as _ASL7
        async with _ASL7() as _sess7:
            await load_module_visibility_to_cache(_sess7)
        print("  [MasterData] Global Visibility cache loaded")
        # System Colors (2026-11-08): colour tokens + default Light/Dark mode.
        from services.system_colors import load_system_colors_to_cache
        async with _ASL7() as _sess7:
            await load_system_colors_to_cache(_sess7)
        print("  [MasterData] System Colors cache loaded")
        from services import whitelabel as _wl_s   # White-label settings (2026-12-12)
        async with _ASL7() as _sess7:
            await _wl_s.load(_sess7)
    except Exception as _gve:
        print(f"  [MasterData] Could not load Global Visibility cache: {_gve}")

    # ── Periodic cache refresh (enables safe multi-worker deployment) ─────────
    # Every in-memory cache above is populated once here and only invalidated
    # by an explicit save-handler call in whichever worker process handled that
    # request. With more than one uvicorn worker, every OTHER worker keeps
    # serving stale data indefinitely (permissions, stage-transition rules,
    # sidebar labels, master dropdown options, ...) since they're separate
    # processes with separate memory. Reloading all of them on a fixed
    # interval bounds that staleness to this interval regardless of which
    # worker made the change, which is what makes it safe to run more than
    # one worker (see deploy/oxypc.service and services/oxypc-inventory.service).
    async def _refresh_all_caches_periodically(interval_seconds: int = 60):
        from database import AsyncSessionLocal as _ASL_periodic
        while True:
            await asyncio.sleep(interval_seconds)
            try:
                async with _ASL_periodic() as _sess:
                    from routers.master import load_all_permissions_to_cache as _p
                    await _p(_sess)
                from routers.sidebar_config import load_sidebar_labels_to_cache as _sc
                async with _ASL_periodic() as _sess:
                    await _sc(_sess)
                from services.software_terms import load_pages as _ltp
                async with _ASL_periodic() as _sess:
                    await _ltp(_sess)
                from routers.landing_pages import load_page_titles_to_cache as _pt
                async with _ASL_periodic() as _sess:
                    await _pt(_sess)
                from services.sidebar_layout import load_alignment_to_cache as _sa
                async with _ASL_periodic() as _sess:
                    await _sa(_sess)
                from routers.landing_pages import load_breadcrumb_settings_to_cache as _bc
                async with _ASL_periodic() as _sess:
                    await _bc(_sess)
                from utils.master_data import refresh_master_cache as _mc
                async with _ASL_periodic() as _sess:
                    await _mc(_sess)
                from routers.master import load_module_visibility_to_cache as _gv
                async with _ASL_periodic() as _sess:
                    await _gv(_sess)
                from services.system_colors import load_system_colors_to_cache as _sc
                async with _ASL_periodic() as _sess:
                    await _sc(_sess)
                from services.control_engine import invalidate_transitions_cache as _itc
                _itc()  # lazy-reloads on next call in this worker
            except Exception as _rce:
                print(f"  [CacheRefresh] Periodic refresh failed (will retry next interval): {_rce}")

    asyncio.create_task(_refresh_all_caches_periodically())
    print("  [CacheRefresh] Periodic cache refresh started (60s interval)")

    # ── Main Dashboard cache warm-up (2026-11-15): first load after a restart
    #    no longer counts everything while the user waits ──────────────────────
    try:
        from services.dashboard_warmup import loop as _dash_warm
        # Not under the test suite (tests/conftest.py sets OXYPC_DB_NULLPOOL=1):
        # a warm-up still running when a test's app shuts down left its DB
        # transaction open, and the next test's start-up ALTER TABLE waited on
        # it forever (2026-11-27).
        if os.environ.get("OXYPC_DB_NULLPOOL") == "1":
            raise RuntimeError("disabled under tests")
        asyncio.create_task(_dash_warm(app))
        print("  [DashWarmup] Dashboard warm-up scheduled (15s after start, then every 10 min)")
    except Exception as _dwe:          # never block startup
        print(f"  [DashWarmup] Not scheduled: {_dwe}")

    # ── Assistant warm-up (2026-12-13): the first question no longer waits for
    #    the Assistant's word lists and cold database reads ────────────────────
    try:
        if os.environ.get("OXYPC_DB_NULLPOOL") == "1":   # same reason as the dashboard warm-up
            raise RuntimeError("disabled under tests")
        from services.assistant_warmup import loop as _asst_warm
        asyncio.create_task(_asst_warm())
        print("  [AssistantWarmup] Assistant warm-up scheduled (25s after start, then every 10 min)")
    except Exception as _awe:          # never block startup
        print(f"  [AssistantWarmup] Not scheduled: {_awe}")

    # ── Daily Report: Daily Stock exports generated every day at 9:00 PM ──────
    try:
        from services.daily_stock_reports import scheduler_loop as _daily_report_loop
        asyncio.create_task(_daily_report_loop())
        print("  [DailyReport] Scheduler started (generates at 9:00 PM)")
    except Exception as _dre:           # never block startup
        print(f"  [DailyReport] Scheduler not started: {_dre}")

    # ── Email to ticket: read the support mailbox every N minutes (2026-12-17) ─
    try:
        if os.environ.get("OXYPC_DB_NULLPOOL") == "1":
            raise RuntimeError("disabled under tests")
        from services.email_inbox import scheduler_loop as _inbox_loop
        asyncio.create_task(_inbox_loop())
        print("  [EmailInbox] Scheduler started (reads the support mailbox when turned on)")
    except Exception as _eie:           # never block startup
        print(f"  [EmailInbox] Not scheduled: {_eie}")

    # ── Attendance: automatic Absent after 6:00 PM (2026-12-02) ──────────────
    try:
        if os.environ.get("OXYPC_DB_NULLPOOL") == "1":
            raise RuntimeError("disabled under tests")
        from services.attendance_auto_absent import scheduler_loop as _auto_absent_loop
        asyncio.create_task(_auto_absent_loop())
        print("  [AutoAbsent] Scheduler started (marks Absent after 6:00 PM)")
    except Exception as _aae:           # never block startup
        print(f"  [AutoAbsent] Not scheduled: {_aae}")

    # ── Competitor website prices: daily at 2:30 AM (2026-11-04) ─────────────
    try:
        from services.competitor_fetch import daily_loop as _comp_daily
        asyncio.create_task(_comp_daily())
        print("  [CompetitorFetch] Daily website price read scheduled (2:30 AM)")
    except Exception as _cfe:           # never block startup
        print(f"  [CompetitorFetch] Not scheduled: {_cfe}")

    # ── Print startup banner ───────────────────────────────────────────────────
    print(f"\n  {APP_NAME} started successfully")
    print(f"  URL: http://localhost:{APP_PORT}")
    print(f"  LAN: http://<your-server-ip>:{APP_PORT}")
    print(f"  Default login: see config.ini or ask your administrator")
    print(f"{'='*50}\n")


def open_browser():
    time.sleep(1.5)
    webbrowser.open(f"http://localhost:{APP_PORT}")


async def _backfill_action_perms_once(sess) -> None:
    """One-time (2026-10-25): the Permission Matrix action ticks are now
    enforced. Before this, every enabled module allowed Add/Upload/Edit even
    when those boxes were unticked, so to keep everyone's current access every
    ENABLED row gets Add, Bulk Upload, Edit, Delete and Pricing ticked. Admin
    then unticks what to restrict. Runs once, recorded in app_settings."""
    from sqlalchemy import text as _t
    done = (await sess.execute(_t("SELECT 1 FROM app_settings WHERE key = 'perm_actions_backfill_v1'"))).first()
    if done:
        return
    await sess.execute(_t("ALTER TABLE role_module_permissions ADD COLUMN IF NOT EXISTS can_delete BOOLEAN DEFAULT TRUE"))
    await sess.execute(_t("ALTER TABLE role_module_permissions ADD COLUMN IF NOT EXISTS can_pricing BOOLEAN DEFAULT TRUE"))
    res = await sess.execute(_t(
        "UPDATE role_module_permissions SET can_add = TRUE, can_upload = TRUE, can_edit = TRUE, "
        "can_delete = TRUE, can_pricing = TRUE WHERE can_enable IS TRUE"))
    await sess.execute(_t(
        "INSERT INTO app_settings (key, value, description, updated_by, updated_at) "
        "VALUES ('perm_actions_backfill_v1', :v, 'Permission action ticks backfilled', 'system', now())"),
        {"v": str(res.rowcount)})
    await sess.commit()
    print(f"  [Perms] Action ticks backfilled on {res.rowcount} enabled matrix row(s)")


async def _master_parent_once(sess) -> None:
    """Master Data linked values (2026-11-06, approved by Pankaj): a nullable
    `parent` column (Product Model Names -> their Make) and uniqueness on
    category + parent + value instead of category + value. Nothing else
    changes for other dropdowns (their parent stays NULL). Safe on every start."""
    from sqlalchemy import text as _t
    for sql in ("ALTER TABLE master_data ADD COLUMN IF NOT EXISTS parent VARCHAR(200)",
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_master_category_parent_value "
                "ON master_data (category, coalesce(parent, ''), value)",
                "ALTER TABLE master_data DROP CONSTRAINT IF EXISTS uq_master_category_value"):
        try:                       # each step on its own: one refusal doesn't undo the others
            await sess.execute(_t(sql))
            await sess.commit()
        except Exception as e:
            await sess.rollback()
            print(f"  [Master] step failed ({sql.split(' ON ')[0][:60]}...): {e}")


async def _add_pricing_split_cols(sess) -> None:
    """Pricing split in three (2026-11-03): Pricing Add / Pricing Export ticks.
    Added NULL — NULL follows the existing Pricing tick (now "Pricing View"),
    so nobody's access changes until an admin sets them. Safe to run on every
    start."""
    from sqlalchemy import text as _t
    await sess.execute(_t("ALTER TABLE role_module_permissions ADD COLUMN IF NOT EXISTS can_pricing_add BOOLEAN"))
    await sess.execute(_t("ALTER TABLE role_module_permissions ADD COLUMN IF NOT EXISTS can_pricing_export BOOLEAN"))
    await sess.commit()


async def _backfill_export_perm_once(sess) -> None:
    """One-time (2026-10-26): new Download / Export tick. Every ENABLED
    matrix row gets it ticked so nobody loses access; admin unticks to
    restrict. Recorded in app_settings like the action backfill above."""
    from sqlalchemy import text as _t
    done = (await sess.execute(_t("SELECT 1 FROM app_settings WHERE key = 'perm_export_backfill_v1'"))).first()
    if done:
        return
    await sess.execute(_t("ALTER TABLE role_module_permissions ADD COLUMN IF NOT EXISTS can_export BOOLEAN DEFAULT TRUE"))
    res = await sess.execute(_t("UPDATE role_module_permissions SET can_export = TRUE WHERE can_enable IS TRUE"))
    await sess.execute(_t(
        "INSERT INTO app_settings (key, value, description, updated_by, updated_at) "
        "VALUES ('perm_export_backfill_v1', :v, 'Download / Export tick backfilled', 'system', now())"),
        {"v": str(res.rowcount)})
    await sess.commit()
    print(f"  [Perms] Download / Export tick backfilled on {res.rowcount} enabled matrix row(s)")


async def _merge_pricing_visibility_once(sess) -> None:
    """One-time (2026-10-26): the old app-wide Pricing Visibility tab is merged
    into the Permission Matrix's per-module Pricing tick, and the tab removed.
      - "Pricing Visible" off -> Pricing unticked on every module of that role
        (a matrix row is added for any module the role has no row for, with
        Enable as it was and every other tick on, so nothing else changes);
      - "Set Price" off -> Pricing unticked on Ready to Sale ('sales').
    The old role_additional_permissions columns are left as they are.
    Recorded in app_settings like the backfills above."""
    from sqlalchemy import text as _t
    import uuid as _uuid
    done = (await sess.execute(_t("SELECT 1 FROM app_settings WHERE key = 'pricing_visibility_merge_v1'"))).first()
    if done:
        return
    from routers.master import PERM_MODULES
    from models.role_permissions import DEFAULT_DISABLED_MODULES
    modules = [m[0] for m in PERM_MODULES]
    rows = (await sess.execute(_t(
        "SELECT role_name, can_view_pricing, can_set_price FROM role_additional_permissions "
        "WHERE role_name <> 'admin' AND (can_view_pricing IS FALSE OR can_set_price IS FALSE)"))).all()
    no_view, no_set, added = [], [], 0
    for role, view, setp in rows:
        targets = modules if view is False else ["sales"]
        (no_view if view is False else no_set).append(role)
        have = {m for (m,) in (await sess.execute(_t(
            "SELECT module FROM role_module_permissions WHERE role_name = :r"), {"r": role})).all()}
        for m in targets:
            if m in have:
                await sess.execute(_t("UPDATE role_module_permissions SET can_pricing = FALSE "
                                      "WHERE role_name = :r AND module = :m"), {"r": role, "m": m})
            else:
                await sess.execute(_t(
                    "INSERT INTO role_module_permissions (id, role_name, module, can_enable, can_add, can_edit, "
                    "can_upload, can_delete, can_pricing, can_export, updated_at, updated_by) VALUES "
                    "(:id, :r, :m, :en, TRUE, TRUE, TRUE, TRUE, FALSE, TRUE, now(), 'system')"),
                    {"id": str(_uuid.uuid4()), "r": role, "m": m, "en": m not in DEFAULT_DISABLED_MODULES})
                added += 1
    note = f"pricing hidden: {','.join(no_view) or '-'}; set price off: {','.join(no_set) or '-'}; rows added: {added}"
    await sess.execute(_t(
        "INSERT INTO app_settings (key, value, description, updated_by, updated_at) "
        "VALUES ('pricing_visibility_merge_v1', :v, 'Pricing Visibility merged into the Permission Matrix', "
        "'system', now())"), {"v": note[:500]})
    await sess.commit()
    print(f"  [Perms] Pricing Visibility merged into the matrix — {note}")


async def _pricing_lockdown_once(sess) -> None:
    """One-time (2026-11-03, Pankaj): Pricing View / Add / Export unticked on
    every module for every role except admin; then Pricing Add ticked on every
    module for spare_parts_manager, inventory_manager and counter_sales.
    A role with no row for a module gets one (Enable as the default, other
    ticks on) — no row means "allowed", so it must exist to switch pricing off.
    Later changes in the Permission Matrix are kept (recorded in app_settings)."""
    from sqlalchemy import text as _t
    import uuid as _uuid
    done = (await sess.execute(_t("SELECT 1 FROM app_settings WHERE key = 'pricing_lockdown_v1'"))).first()
    if done:
        return
    from routers.admin import _role_data
    from routers.master import PERM_MODULES
    from models.role_permissions import DEFAULT_DISABLED_MODULES
    add_roles = {"spare_parts_manager", "inventory_manager", "counter_sales"}
    modules = [m[0] for m in PERM_MODULES]
    roles = {r for r, _ in (await _role_data(sess))[0]} | add_roles
    roles |= {r for (r,) in (await sess.execute(_t("SELECT DISTINCT role_name FROM role_module_permissions"))).all()}
    roles.discard("admin")
    added = 0
    for role in sorted(roles):
        have = {m for (m,) in (await sess.execute(_t(
            "SELECT module FROM role_module_permissions WHERE role_name = :r"), {"r": role})).all()}
        for m in modules:
            if m not in have:
                await sess.execute(_t(
                    "INSERT INTO role_module_permissions (id, role_name, module, can_enable, can_add, can_edit, "
                    "can_upload, can_delete, can_pricing, can_export, updated_at, updated_by) VALUES "
                    "(:id, :r, :m, :en, TRUE, TRUE, TRUE, TRUE, FALSE, TRUE, now(), 'system')"),
                    {"id": str(_uuid.uuid4()), "r": role, "m": m, "en": m not in DEFAULT_DISABLED_MODULES})
                added += 1
        await sess.execute(_t(
            "UPDATE role_module_permissions SET can_pricing = FALSE, can_pricing_add = :pa, "
            "can_pricing_export = FALSE, updated_at = now(), updated_by = 'system' WHERE role_name = :r"),
            {"r": role, "pa": role in add_roles})
    note = f"roles: {len(roles)}; pricing add kept for: {','.join(sorted(add_roles))}; rows added: {added}"
    await sess.execute(_t(
        "INSERT INTO app_settings (key, value, description, updated_by, updated_at) "
        "VALUES ('pricing_lockdown_v1', :v, 'Pricing View/Add/Export off for all roles except admin', "
        "'system', now())"), {"v": note[:500]})
    await sess.commit()
    print(f"  [Perms] Pricing lockdown applied — {note}")


async def _pricing_add_finance_once(sess) -> None:
    """One-time (2026-11-04, Pankaj): finance_manager joins the Pricing Add roles
    (with spare_parts_manager, inventory_manager, counter_sales) — Pricing Add
    ticked on every module; Pricing View / Export stay off. Runs after
    pricing_lockdown_v1, so it also applies where that already ran."""
    from sqlalchemy import text as _t
    done = (await sess.execute(_t("SELECT 1 FROM app_settings WHERE key = 'pricing_add_finance_v1'"))).first()
    if done:
        return
    res = await sess.execute(_t(
        "UPDATE role_module_permissions SET can_pricing_add = TRUE, updated_at = now(), updated_by = 'system' "
        "WHERE role_name = 'finance_manager'"))
    await sess.execute(_t(
        "INSERT INTO app_settings (key, value, description, updated_by, updated_at) "
        "VALUES ('pricing_add_finance_v1', :v, 'Pricing Add on for finance_manager', 'system', now())"),
        {"v": str(res.rowcount)})
    await sess.commit()
    print(f"  [Perms] Pricing Add on for finance_manager — {res.rowcount} matrix row(s)")


async def _telecaller_lead_delete_admin_only_once(sess) -> None:
    """One-time (2026-12-14, Pankaj): Telecaller Lead -> Delete (permanently
    delete leads) is admin only for now. Unticks Delete on that module for
    every role; an admin can tick it per role in the Permission Matrix later."""
    from sqlalchemy import text as _t
    done = (await sess.execute(_t("SELECT 1 FROM app_settings WHERE key = 'telecaller_lead_delete_admin_v1'"))).first()
    if done:
        return
    res = await sess.execute(_t("UPDATE role_module_permissions SET can_delete = FALSE, updated_at = now(), "
                                "updated_by = 'system' WHERE module = 'telecaller_leads' "
                                "AND role_name <> 'admin' AND can_delete IS DISTINCT FROM FALSE"))
    await sess.execute(_t(
        "INSERT INTO app_settings (key, value, description, updated_by, updated_at) "
        "VALUES ('telecaller_lead_delete_admin_v1', :v, 'Telecaller Lead Delete admin only', 'system', now())"),
        {"v": str(res.rowcount)})
    await sess.commit()
    print(f"  [Perms] Telecaller Lead Delete admin only — {res.rowcount} matrix row(s)")


async def _dashboard_view_off_once(sess) -> None:
    """One-time (2026-11-14, Pankaj): Dashboard View off for every role. The
    column (role_module_permissions.can_dashboard) may already have been added
    with the earlier default of true, so clear it once; admins tick it per role
    in the Permission Matrix afterwards. Admin always sees dashboards."""
    from sqlalchemy import text as _t
    done = (await sess.execute(_t("SELECT 1 FROM app_settings WHERE key = 'dashboard_view_off_v1'"))).first()
    if done:
        return
    cols = (await sess.execute(_t("SELECT 1 FROM information_schema.columns WHERE table_name = 'role_module_permissions' "
                                  "AND column_name = 'can_dashboard'"))).first()
    if not cols:
        return   # column not added yet (db_validator adds it); run again next start
    await sess.execute(_t("ALTER TABLE role_module_permissions ALTER COLUMN can_dashboard SET DEFAULT false"))
    res = await sess.execute(_t("UPDATE role_module_permissions SET can_dashboard = FALSE "
                                "WHERE can_dashboard IS DISTINCT FROM FALSE"))
    await sess.execute(_t(
        "INSERT INTO app_settings (key, value, description, updated_by, updated_at) "
        "VALUES ('dashboard_view_off_v1', :v, 'Dashboard View off for every role', 'system', now())"),
        {"v": str(res.rowcount)})
    await sess.commit()
    print(f"  [Perms] Dashboard View off for every role — {res.rowcount} matrix row(s)")


async def _apply_account_status_once(sess) -> None:
    """One-time (2026-11-01): Account Active only when KYC + Credit verified.
    Credit is new (pending for all), so non-blacklisted accounts become inactive."""
    from sqlalchemy import text as _t
    done = (await sess.execute(_t("SELECT 1 FROM app_settings WHERE key = 'account_status_kyc_credit_v1'"))).first()
    if done:
        return
    res = await sess.execute(_t(
        "UPDATE crm_contacts SET status = CASE WHEN kyc_verified AND credit_verified "
        "THEN 'active' ELSE 'inactive' END "
        "WHERE COALESCE(status,'') <> 'blacklisted'"))
    await sess.execute(_t(
        "INSERT INTO app_settings (key, value, description, updated_by, updated_at) "
        "VALUES ('account_status_kyc_credit_v1', :v, 'Account status set from KYC + Credit verification', 'system', now())"),
        {"v": str(res.rowcount)})
    await sess.commit()
    print(f"  [CRM] Account status recalculated on {res.rowcount} account(s)")


async def _migrate_sourcing_stages_once(sess) -> None:
    """One-time (2026-10-27): Sourcing Deal stages reworked (models/crm.py
    SOURCING_STAGES). Old keys on existing deals are mapped:
    quoted -> quote, agreed -> negotiation, po_raised -> purchase_order.
    Recorded in app_settings like the backfills above."""
    from sqlalchemy import text as _t
    done = (await sess.execute(_t("SELECT 1 FROM app_settings WHERE key = 'sourcing_stages_v2'"))).first()
    if done:
        return
    res = await sess.execute(_t(
        "UPDATE crm_sourcing_deals SET stage = CASE stage "
        "WHEN 'quoted' THEN 'quote' WHEN 'agreed' THEN 'negotiation' "
        "WHEN 'po_raised' THEN 'purchase_order' END "
        "WHERE stage IN ('quoted', 'agreed', 'po_raised')"))
    await sess.execute(_t(
        "INSERT INTO app_settings (key, value, description, updated_by, updated_at) "
        "VALUES ('sourcing_stages_v2', :v, 'Sourcing Deal stages mapped to the new list', 'system', now())"),
        {"v": str(res.rowcount)})
    await sess.commit()
    print(f"  [CRM] Sourcing Deal stages mapped on {res.rowcount} deal(s)")


async def _backfill_quote_opportunity_once(sess) -> None:
    """One-time (2026-11-01): crm_quotes.opportunity_id filled from each Buyer
    Deal's current quote, so existing links survive the multi-quote change."""
    from sqlalchemy import text as _t
    done = (await sess.execute(_t("SELECT 1 FROM app_settings WHERE key = 'quote_opportunity_backfill_v1'"))).first()
    if done:
        return
    res = await sess.execute(_t(
        "UPDATE crm_quotes q SET opportunity_id = o.id FROM crm_sales_opportunities o "
        "WHERE o.quote_id = q.id AND q.opportunity_id IS NULL"))
    await sess.execute(_t(
        "INSERT INTO app_settings (key, value, description, updated_by, updated_at) "
        "VALUES ('quote_opportunity_backfill_v1', :v, 'Quotes linked to their Buyer Deal', 'system', now())"),
        {"v": str(res.rowcount)})
    await sess.commit()
    print(f"  [CRM] {res.rowcount} quote(s) linked to their Buyer Deal")


async def _backfill_from_entity_once(sess) -> None:
    """One-time (2026-11-10, Pankaj): From Entity on existing accounts, deals,
    quotes and POs filled from the creator's profile entity (users.entity).
    Rows whose creator has no entity (or no longer exists) stay blank."""
    import json as _json
    from sqlalchemy import text as _t
    done = (await sess.execute(_t("SELECT 1 FROM app_settings WHERE key = 'from_entity_backfill_v1'"))).first()
    if done:
        return
    counts = {}
    for table in ("crm_contacts", "crm_sourcing_deals", "crm_sales_opportunities", "crm_quotes", "crm_purchase_orders"):
        res = await sess.execute(_t(
            f"UPDATE {table} t SET from_entity = u.entity FROM users u "
            f"WHERE t.from_entity IS NULL AND t.created_by = u.username AND u.entity IS NOT NULL AND u.entity <> ''"))
        counts[table] = res.rowcount
    await sess.execute(_t(
        "INSERT INTO app_settings (key, value, description, updated_by, updated_at) "
        "VALUES ('from_entity_backfill_v1', :v, 'From Entity filled from the creator''s profile entity', 'system', now())"),
        {"v": _json.dumps(counts)})
    await sess.commit()
    print(f"  [CRM] From Entity backfilled: {counts}")


async def _quotations_v2_once(sess) -> None:
    """One-time (2026-11-10, Pankaj): both quotation kinds move to one status
    flow (Added -> Negotiation -> Approved / Rejected / Expired) and new
    numbers: Deal Quotes QT-DEAL-<MMYYYY><NNNN>, Telecalling Quotations
    QT-TELE-<MMYYYY><NNNN>. Existing rows are mapped and renumbered (oldest
    first, NNNN per month of the quote date); each renumber is written to the
    audit log so the record's History shows the old number."""
    import json as _json
    from sqlalchemy import text as _t
    from utils.quote_numbers import OLD_STATUS_MAP, month_prefix
    done = (await sess.execute(_t("SELECT 1 FROM app_settings WHERE key = 'quotations_v2'"))).first()
    if done:
        return
    counts = {}
    for table, kind, date_sql, audit_action in (
            ("crm_quotes", "DEAL", "COALESCE(quote_date, created_at::date, CURRENT_DATE)", "CRM_QUOTE_RENUMBERED"),
            ("dealer_quotations", "TELE", "COALESCE(created_at::date, CURRENT_DATE)", "DEALER_QUOTATION_RENUMBERED")):
        for old, new in OLD_STATUS_MAP.items():
            await sess.execute(_t(f"UPDATE {table} SET status = :n WHERE status = :o"), {"n": new, "o": old})
        await sess.execute(_t(f"UPDATE {table} SET status = 'added' WHERE status IS NULL OR status = ''"))
        rows = (await sess.execute(_t(
            f"SELECT id, quote_number, {date_sql} AS d FROM {table} "
            f"WHERE quote_number NOT LIKE 'QT-{kind}-%' ORDER BY {date_sql}, created_at, quote_number"))).all()
        seq = {}
        for rid, old_no, d in rows:
            prefix = month_prefix(kind, d)
            if prefix not in seq:
                last = (await sess.execute(_t(f"SELECT MAX(quote_number) FROM {table} WHERE quote_number LIKE :p"),
                                           {"p": prefix + "%"})).scalar()
                seq[prefix] = int(last[len(prefix):]) if last and last[len(prefix):].isdigit() else 0
            seq[prefix] += 1
            new_no = f"{prefix}{seq[prefix]:04d}"
            await sess.execute(_t(f"UPDATE {table} SET quote_number = :n WHERE id = :i"), {"n": new_no, "i": rid})
            await sess.execute(_t(
                "INSERT INTO audit_logs (id, username, action, table_name, record_id, old_value, new_value, notes, timestamp) "
                "VALUES (gen_random_uuid(), 'system', :a, :t, :r, :o, :n, :nt, now())"),
                {"a": audit_action, "t": table, "r": str(rid), "o": _json.dumps({"quote_number": old_no}),
                 "n": _json.dumps({"quote_number": new_no}), "nt": f"Renumbered {old_no} -> {new_no}"})
        counts[table] = len(rows)
    await sess.execute(_t(
        "INSERT INTO app_settings (key, value, description, updated_by, updated_at) "
        "VALUES ('quotations_v2', :v, 'Quotation statuses mapped and numbers moved to QT-DEAL / QT-TELE', 'system', now())"),
        {"v": _json.dumps(counts)})
    await sess.commit()
    print(f"  [CRM] Quotations v2: renumbered {counts}")


async def _deal_ids_v2_once(sess) -> None:
    """One-time (2026-11-10, Pankaj): existing deals move to the new IDs —
    Supplier Deals SUPP-DEAL-<MMYYYY><NNNN> (were SD-<year>-<n>), Customer
    Deals CUST-DEAL-<MMYYYY><NNNN> (were OPP-<year>-<n>). Oldest first, NNNN
    per month the deal was created; each renumber is written to the audit log
    so the deal's History shows the old ID."""
    import json as _json
    from sqlalchemy import text as _t
    from utils.quote_numbers import SUPPLIER_DEAL_BASE, CUSTOMER_DEAL_BASE
    done = (await sess.execute(_t("SELECT 1 FROM app_settings WHERE key = 'deal_ids_v2'"))).first()
    if done:
        return
    counts = {}
    for table, col, base, audit_action in (
            ("crm_sourcing_deals", "deal_number", SUPPLIER_DEAL_BASE, "CRM_SOURCING_DEAL_RENUMBERED"),
            ("crm_sales_opportunities", "opp_number", CUSTOMER_DEAL_BASE, "CRM_SALES_DEAL_RENUMBERED")):
        date_sql = "COALESCE(created_at::date, CURRENT_DATE)"
        rows = (await sess.execute(_t(
            f"SELECT id, {col}, {date_sql} AS d FROM {table} "
            f"WHERE {col} NOT LIKE '{base}-%' ORDER BY {date_sql}, created_at, {col}"))).all()
        seq = {}
        for rid, old_no, d in rows:
            prefix = f"{base}-{d.month:02d}{d.year}"
            if prefix not in seq:
                last = (await sess.execute(_t(f"SELECT MAX({col}) FROM {table} WHERE {col} LIKE :p"),
                                           {"p": prefix + "%"})).scalar()
                seq[prefix] = int(last[len(prefix):]) if last and last[len(prefix):].isdigit() else 0
            seq[prefix] += 1
            new_no = f"{prefix}{seq[prefix]:04d}"
            await sess.execute(_t(f"UPDATE {table} SET {col} = :n WHERE id = :i"), {"n": new_no, "i": rid})
            await sess.execute(_t(
                "INSERT INTO audit_logs (id, username, action, table_name, record_id, old_value, new_value, notes, timestamp) "
                "VALUES (gen_random_uuid(), 'system', :a, :t, :r, :o, :n, :nt, now())"),
                {"a": audit_action, "t": table, "r": str(rid), "o": _json.dumps({col: old_no}),
                 "n": _json.dumps({col: new_no}), "nt": f"Renumbered {old_no} -> {new_no}"})
        counts[table] = len(rows)
    await sess.execute(_t(
        "INSERT INTO app_settings (key, value, description, updated_by, updated_at) "
        "VALUES ('deal_ids_v2', :v, 'Deal IDs moved to SUPP-DEAL / CUST-DEAL', 'system', now())"),
        {"v": _json.dumps(counts)})
    await sess.commit()
    print(f"  [CRM] Deal IDs v2: renumbered {counts}")


async def _order_ids_v2_once(sess) -> None:
    """One-time (2026-11-10, Pankaj): existing orders move to the new IDs —
    Sales Orders SO-DEAL-<MMYYYY><NNNN> (were SO-<year>-<n>), Purchase Orders
    PO-DEAL-<MMYYYY><NNNN> (were PO-<year>-<n>). Oldest first, NNNN per month
    of the order date; each renumber is written to the audit log so the
    order's History shows the old ID. Text already written elsewhere (notes,
    payment remarks) keeps the old ID as history."""
    import json as _json
    from sqlalchemy import text as _t
    from utils.quote_numbers import SALES_ORDER_BASE, PURCHASE_ORDER_BASE
    done = (await sess.execute(_t("SELECT 1 FROM app_settings WHERE key = 'order_ids_v2'"))).first()
    if done:
        return
    counts = {}
    for table, col, base, date_sql, audit_action in (
            ("crm_sales_orders", "so_number", SALES_ORDER_BASE,
             "COALESCE(so_date, created_at::date, CURRENT_DATE)", "CRM_SALES_ORDER_RENUMBERED"),
            ("crm_purchase_orders", "po_number", PURCHASE_ORDER_BASE,
             "COALESCE(po_date, created_at::date, CURRENT_DATE)", "CRM_PO_RENUMBERED")):
        rows = (await sess.execute(_t(
            f"SELECT id, {col}, {date_sql} AS d FROM {table} "
            f"WHERE {col} NOT LIKE '{base}-%' ORDER BY {date_sql}, created_at, {col}"))).all()
        seq = {}
        for rid, old_no, d in rows:
            prefix = f"{base}-{d.month:02d}{d.year}"
            if prefix not in seq:
                last = (await sess.execute(_t(f"SELECT MAX({col}) FROM {table} WHERE {col} LIKE :p"),
                                           {"p": prefix + "%"})).scalar()
                seq[prefix] = int(last[len(prefix):]) if last and last[len(prefix):].isdigit() else 0
            seq[prefix] += 1
            new_no = f"{prefix}{seq[prefix]:04d}"
            await sess.execute(_t(f"UPDATE {table} SET {col} = :n WHERE id = :i"), {"n": new_no, "i": rid})
            await sess.execute(_t(
                "INSERT INTO audit_logs (id, username, action, table_name, record_id, old_value, new_value, notes, timestamp) "
                "VALUES (gen_random_uuid(), 'system', :a, :t, :r, :o, :n, :nt, now())"),
                {"a": audit_action, "t": table, "r": str(rid), "o": _json.dumps({col: old_no}),
                 "n": _json.dumps({col: new_no}), "nt": f"Renumbered {old_no} -> {new_no}"})
        counts[table] = len(rows)
    await sess.execute(_t(
        "INSERT INTO app_settings (key, value, description, updated_by, updated_at) "
        "VALUES ('order_ids_v2', :v, 'Order IDs moved to SO-DEAL / PO-DEAL', 'system', now())"),
        {"v": _json.dumps(counts)})
    await sess.commit()
    print(f"  [CRM] Order IDs v2: renumbered {counts}")


async def _deal_lead_stage_once(sess) -> None:
    """One-time (2026-11-10, Pankaj): Lead Generated is always done once a deal
    exists. Deals still sitting at "lead" move to Contacted when they already
    have prices (Pricing Added done), else to Pricing Added. Each move is
    written to the audit log."""
    import json as _json
    from sqlalchemy import text as _t
    done = (await sess.execute(_t("SELECT 1 FROM app_settings WHERE key = 'deal_lead_stage_v1'"))).first()
    if done:
        return
    counts = {}
    for table, priced, action in (
            ("crm_sourcing_deals", "COALESCE(asking_price_unit, our_offer_unit, asking_price_total, our_offer_total, 0) > 0",
             "CRM_SOURCING_STAGE_MOVED"),
            ("crm_sales_opportunities", "COALESCE(budget_per_unit, estimated_value, 0) > 0", "CRM_SALES_STAGE_MOVED")):
        rows = (await sess.execute(_t(
            f"UPDATE {table} SET stage = CASE WHEN {priced} THEN 'contacted' ELSE 'pricing' END "
            f"WHERE stage = 'lead' RETURNING id, stage"))).all()
        for rid, st in rows:
            await sess.execute(_t(
                "INSERT INTO audit_logs (id, username, action, table_name, record_id, old_value, new_value, notes, timestamp) "
                "VALUES (gen_random_uuid(), 'system', :a, :t, :r, :o, :n, :nt, now())"),
                {"a": action, "t": table, "r": str(rid), "o": _json.dumps({"stage": "lead"}),
                 "n": _json.dumps({"stage": st}), "nt": f"Lead Generated done -> {st}"})
        counts[table] = len(rows)
    await sess.execute(_t(
        "INSERT INTO app_settings (key, value, description, updated_by, updated_at) "
        "VALUES ('deal_lead_stage_v1', :v, 'Deals at Lead moved to Pricing Added / Contacted', 'system', now())"),
        {"v": _json.dumps(counts)})
    await sess.commit()
    print(f"  [CRM] Deals at Lead moved on: {counts}")


async def _drop_buyer_po_stage_once(sess) -> None:
    """One-time (2026-11-01): Purchase Order stage removed from Buyer Deals.
    Deals sitting on it move on to Payment. Old po_* step rows are left as history."""
    from sqlalchemy import text as _t
    done = (await sess.execute(_t("SELECT 1 FROM app_settings WHERE key = 'buyer_po_stage_dropped_v1'"))).first()
    if done:
        return
    res = await sess.execute(_t(
        "UPDATE crm_sales_opportunities SET stage = 'payment' WHERE stage = 'purchase_order'"))
    await sess.execute(_t(
        "INSERT INTO app_settings (key, value, description, updated_by, updated_at) "
        "VALUES ('buyer_po_stage_dropped_v1', :v, 'Buyer Deal Purchase Order stage removed', 'system', now())"),
        {"v": str(res.rowcount)})
    await sess.commit()
    print(f"  [CRM] Buyer Deal PO stage removed — {res.rowcount} deal(s) moved to Payment")


async def _migrate_sales_stages_once(sess) -> None:
    """One-time (2026-10-27): Buyer Deal (sales opportunity) stages reworked to
    the Sourcing Deal style (models/crm.py SALES_STAGES). Old keys mapped:
    requirement / availability -> screening, quoted -> quote,
    confirmed / invoiced -> sales_order, delivered -> received.
    Recorded in app_settings like the backfills above."""
    from sqlalchemy import text as _t
    done = (await sess.execute(_t("SELECT 1 FROM app_settings WHERE key = 'sales_stages_v2'"))).first()
    if done:
        return
    res = await sess.execute(_t(
        "UPDATE crm_sales_opportunities SET stage = CASE stage "
        "WHEN 'requirement' THEN 'screening' WHEN 'availability' THEN 'screening' "
        "WHEN 'quoted' THEN 'quote' WHEN 'confirmed' THEN 'sales_order' "
        "WHEN 'invoiced' THEN 'sales_order' WHEN 'delivered' THEN 'received' END "
        "WHERE stage IN ('requirement', 'availability', 'quoted', 'confirmed', 'invoiced', 'delivered')"))
    await sess.execute(_t(
        "INSERT INTO app_settings (key, value, description, updated_by, updated_at) "
        "VALUES ('sales_stages_v2', :v, 'Buyer Deal stages mapped to the new list', 'system', now())"),
        {"v": str(res.rowcount)})
    await sess.commit()
    print(f"  [CRM] Buyer Deal stages mapped on {res.rowcount} deal(s)")


if __name__ == "__main__":
    # Open browser only when explicitly requested (set OXYPC_OPEN_BROWSER=0 to disable)
    if os.environ.get("OXYPC_OPEN_BROWSER", "1") == "1":
        t = threading.Thread(target=open_browser, daemon=True)
        t.start()

    uvicorn.run(
        "main:app",
        host=APP_HOST,
        port=APP_PORT,
        reload=False,
        log_level="info",
        workers=1,          # single async worker — avoids stale in-memory caches (_PERM_CACHE, _transitions_cache) across forked processes
        # Behind Railway's proxy: trust X-Forwarded-Proto/-For so request.url.scheme is
        # the real client scheme. Without this the HTTPS-redirect middleware loops.
        proxy_headers=True,
        forwarded_allow_ips="*",
        server_header=False,   # don't advertise uvicorn (Data Security Checklist E2)
    )

