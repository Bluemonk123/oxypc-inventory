import os
from fastapi.templating import Jinja2Templates as _StarletteJinja2Templates

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


class Jinja2Templates(_StarletteJinja2Templates):
    """Accepts both TemplateResponse call styles (2026-11-29, Data Security
    Checklist B8): the app's long-standing TemplateResponse("page.html",
    {"request": request, ...}) and Starlette 1.x's required
    TemplateResponse(request, "page.html", {...}). Starlette 1.x removed the
    old style; this keeps every existing call working on old and new
    Starlette, so the framework can be upgraded for its security fixes."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # <script nonce="{{ csp_nonce() }}"> — see utils/csp.py (C9, 2026-12-05)
        from utils.csp import csp_nonce
        self.env.globals["csp_nonce"] = csp_nonce

    def TemplateResponse(self, *args, **kwargs):   # noqa: N802 — Starlette's name
        if args and isinstance(args[0], str):
            name = args[0]
            context = args[1] if len(args) > 1 else kwargs.pop("context", {}) or {}
            request = context.get("request") if isinstance(context, dict) else None
            rest = args[2:]
            if request is not None:
                return super().TemplateResponse(request, name, context, *rest, **kwargs)
        return super().TemplateResponse(*args, **kwargs)


templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

# ── Static asset cache-busting ────────────────────────────────────────────────
# Browsers cache /static/* aggressively since StaticFiles sends no explicit
# Cache-Control header (only Last-Modified/ETag), so CSS/JS edits can silently
# not show up for users until a hard refresh. Append this as a ?v= query string
# on asset URLs so every restart forces a fresh fetch.
# Version off the newest mtime across the app-wide assets we cache-bust, so
# editing any one of them (not just app.css) forces browsers to refetch.
_VERSIONED_ASSETS = [
    os.path.join(BASE_DIR, "static", "js", "csp-actions.js"),   # inline-handler replacement (C9, 2026-12-05)
    os.path.join(BASE_DIR, "static", "css", "app.css"),
    os.path.join(BASE_DIR, "static", "js", "form-autosave.js"),
    # global-table.js is tagged with this same ?v= stamp in base.html but was
    # missing from this list (2026-09-03 bug) — editing it alone never moved
    # ASSET_VERSION, so a browser that had already cached an older copy under
    # the unchanged ?v=N URL kept running it indefinitely, even across server
    # restarts. Confirmed live: a frozen-column header that scrolled away
    # like a normal column in one browser but stayed pinned in another,
    # despite both hitting the same deployed HEAD — a stale-cache symptom,
    # not a real position:sticky engine gap between browsers.
    os.path.join(BASE_DIR, "static", "js", "global-table.js"),
    os.path.join(BASE_DIR, "static", "js", "filter-fields.js"),
    os.path.join(BASE_DIR, "static", "js", "mobile-sheet.js"),   # phone bottom sheet for dropdowns + dates (2026-12-05)
    # Same stale-cache gap as global-table.js above, found the same way: the
    # dropdown-positioning fix landed in this file and deployed cleanly, but
    # templates/workid_status/list.html's <script src> had no ?v= stamp, so
    # browsers that had already loaded the old copy kept running it forever.
    os.path.join(BASE_DIR, "static", "js", "multiselect-filter.js"),
    # Same gap, found proactively rather than reported: already tagged with
    # ?v={{ ASSET_VERSION }} in templates/cosmetic/received.html but missing
    # here since it was added — fixed before it could bite the same way, now
    # that templates/lots/trc_production.html adopts it too.
    os.path.join(BASE_DIR, "static", "js", "tag-scan-autocheck.js"),
    # Top-bar Search / Scan box (2026-10-24), loaded on every page by base.html.
    os.path.join(BASE_DIR, "static", "js", "topbar-search.js"),
    os.path.join(BASE_DIR, "static", "js", "quick-add.js"),   # top-bar "+" menu (2026-11-08)
    # Shared date + export format (2026-11-04), loaded on every page.
    os.path.join(BASE_DIR, "static", "js", "date-export.js"),
    # General JS, loaded on every page; holds oxtShort() for tile counts
    # (Lk / Cr) since 2026-11-08, when base.html started tagging it ?v=.
    os.path.join(BASE_DIR, "static", "js", "app.js"),
    # Global toast (2026-10-31) — tagged ?v= in base.html but was missing here,
    # so editing it alone never busted a browser cache (found 2026-11-04).
    os.path.join(BASE_DIR, "static", "js", "toast.js"),
    # Option C dashboard kit (2026-11-16): tagged ?v= in base.html but missing
    # here, so the Product Master pipeline strip showed unstyled from a cached
    # dash.css after an update.
    os.path.join(BASE_DIR, "static", "css", "dash.css"),
    os.path.join(BASE_DIR, "static", "js", "dash.js"),
    # Model Summary card tabs / header search and the Model cards (2026-11-18):
    # also tagged ?v=; missing here, so a changed script stayed cached.
    os.path.join(BASE_DIR, "static", "js", "ms-card.js"),
    os.path.join(BASE_DIR, "static", "js", "model-cards.js"),
    # Same gap found for these (tagged ?v= but not listed).
    os.path.join(BASE_DIR, "static", "js", "deal-account-link.js"),
    os.path.join(BASE_DIR, "static", "js", "pill-counts.js"),
    os.path.join(BASE_DIR, "static", "js", "secondary-table.js"),
]
# 2026-12-14: the list above kept falling behind (21 more stamped files were
# missing — motion.js, pwa.js, assistant.js, dark.css, theme-a2.css …), so a
# change to one of them alone left phones on the old copy. Every CSS / JS file
# under static/ now feeds the version, so a new file can never be left out.
for _sub in ("css", "js"):
    for _root, _dirs, _files in os.walk(os.path.join(BASE_DIR, "static", _sub)):
        for _f in _files:
            if _f.endswith((".css", ".js")):
                _p = os.path.join(_root, _f)
                if _p not in _VERSIONED_ASSETS:
                    _VERSIONED_ASSETS.append(_p)
try:
    ASSET_VERSION = str(int(max(
        os.path.getmtime(p) for p in _VERSIONED_ASSETS if os.path.exists(p)
    )))
except (OSError, ValueError):
    ASSET_VERSION = "1"
templates.env.globals["ASSET_VERSION"] = ASSET_VERSION

# App build id (2026-12-09, installed-app "Update" prompt): the newest change
# time of the app's code files at start-up. Every deploy that changes a file
# gives a new id; the installed app compares it with /app-version and offers
# "Update" when they differ.
def _app_build() -> str:
    newest = 0.0
    for sub in ("routers", "services", "templates", "static/js", "static/css", "models", "utils", "auth"):
        for root, _dirs, files in os.walk(os.path.join(BASE_DIR, sub)):
            for f in files:
                if f.endswith((".py", ".html", ".js", ".css")):
                    try:
                        newest = max(newest, os.path.getmtime(os.path.join(root, f)))
                    except OSError:
                        pass
    return str(int(newest)) if newest else ASSET_VERSION
APP_BUILD = _app_build()
templates.env.globals["APP_BUILD"] = APP_BUILD
from config import WHATSAPP_ENABLED as _WA_ON
templates.env.globals["whatsapp_enabled"] = _WA_ON   # WhatsApp features off unless OXYPC_WHATSAPP_ENABLED=1 (2026-11-29)

from config import STAGING as _STAGING, MAIN_SERVER_URL as _MAIN_URL


def _is_staging(request=None) -> bool:
    """True only on the staging server, i.e. when OXYPC_STAGING=1 is set there
    (2026-11-30). Deliberately not guessed from the host name: app.oxypc.org
    points at the current production box until the server swap is done."""
    return _STAGING


templates.env.globals["is_staging"] = _is_staging
templates.env.globals["MAIN_SERVER_URL"] = _MAIN_URL


# ── Datetime display filters ──────────────────────────────────────────────────
# Timestamps are now stored in the configured app timezone (default: IST/Asia/Kolkata).
# These filters simply format the stored value directly — no UTC conversion needed.
# Old records stored as UTC will display UTC time (slightly off) — acceptable
# for this internal system; new records going forward will show IST correctly.

def ist_format(dt, fmt="%d-%m-%Y %H:%M"):
    """Jinja2 filter: format a datetime for display (stored in app timezone)."""
    if dt is None:
        return "—"
    return dt.strftime(fmt)


def ist_date(dt):
    return ist_format(dt, "%d-%m-%Y")


def ist_time(dt):
    return ist_format(dt, "%H:%M")


def ist_datetime(dt):
    return ist_format(dt, "%d-%m-%Y %H:%M")


# Register Jinja2 filters
templates.env.filters["ist"]          = ist_format    # {{ dt | ist }}
templates.env.filters["ist_date"]     = ist_date      # {{ dt | ist_date }}
templates.env.filters["ist_time"]     = ist_time      # {{ dt | ist_time }}
templates.env.filters["ist_datetime"] = ist_datetime  # {{ dt | ist_datetime }}

# Short entity labels: OxyPC / Renew / Deshwal (2026-12-06) — {{ name | entity_label }}
from utils.entity_labels import entity_label
templates.env.filters["entity_label"] = entity_label


from utils.amounts import inr  # noqa: E402  full Indian grouping (documents, exports)
templates.env.filters["inr"] = inr  # {{ amount | inr }} -> Indian lakh/crore grouping


from utils.amounts import amt  # noqa: E402  short on-screen amounts (2026-12-06)
templates.env.filters["amt"] = amt  # {{ amount | amt }} -> 1.23 Lk / 4.56 Cr / 7.89 Ar on screens

# Printed documents (2026-12-02): {{ no | barcode_svg }} Code128, {{ gstin | pan_from_gstin }}
from utils.doc_barcode import barcode_svg as _barcode_svg, pan_from_gstin as _pan_from_gstin  # noqa: E402
templates.env.filters["barcode_svg"] = _barcode_svg
templates.env.filters["pan_from_gstin"] = _pan_from_gstin


def tile_num(value, decimals=None):
    """Tile count text (2026-11-08, Pankaj): Indian short form from one lakh
    up -- 1,25,000 -> "1.250 Lk", 2,40,00,000 -> "2.400 Cr" (three decimals)
    -- for plain numbers and for rupee strings like "₹2,76,120" (-> "₹2.761 Lk"). The full figure
    goes in a hover tooltip. Below a lakh: thousands grouping as before.
    Anything else (—, "1 / 24", "100.0%") is returned unchanged."""
    from markupsafe import Markup, escape
    prefix, num = "", None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        num = float(value)
    elif isinstance(value, str):
        txt = value.strip()
        body = txt
        if body.startswith("-₹"):
            prefix, body = "₹", "-" + body[2:]
        elif body.startswith("₹"):
            prefix, body = "₹", body[1:]
        try:
            num = float(body.replace(",", ""))
        except ValueError:
            return value
    else:
        return value
    full = (prefix and ("-₹" if num < 0 else "₹") + inr(abs(num))) or (
        "{:,}".format(int(num)) if float(num).is_integer() else "{:,}".format(num))
    a = abs(num)
    if a < 1e5:
        if isinstance(value, str):
            return value
        return full
    # Ar (arab = 100 Cr) added 2026-12-06 with the on-screen short amounts.
    unit, div = ("Ar", 1e9) if a >= 1e9 else ("Cr", 1e7) if a >= 1e7 else ("Lk", 1e5)
    if decimals is None:            # rupees 2 decimals (₹2.75 Cr), counts 3 (1.250 Lk) — 2026-12-04, Pankaj
        decimals = 2 if prefix else 3
    short = "%.*f" % (decimals, a / div)  # 3 decimals: 3.211 Lk, 2.400 Cr (2026-11-08); Spare Parts Value 2 (2026-12-04)
    sign = "-" if num < 0 else ""
    text = f"{sign}{prefix}{short} {unit}"
    if not prefix:
        full = inr(num)  # tooltip in Indian grouping: 1,25,000
    return Markup('<span title="%s">%s</span>') % (escape(full), escape(text))


templates.env.globals["tile_num"] = tile_num  # tile counts: 1.250 Lk / 2.400 Cr

# System Colors (2026-11-08): admin-editable colour tokens + per-user Light/Dark.
from services.system_colors import css as _system_colors_css, theme_mode as _theme_mode
templates.env.globals["system_colors_css"] = _system_colors_css
# White-label (2026-12-12): {{ site_brand.short_name }} / {{ "… — OxyPC" | brand }} — services/whitelabel.py
from services import whitelabel as _wl
templates.env.globals["site_brand"] = _wl.Brand()
from services.system_colors import print_css as _sc_print_css   # system colours for printed / standalone pages (2026-12-13)
templates.env.globals["system_colors_print_css"] = _sc_print_css
templates.env.filters["brand"] = _wl.text
templates.env.globals["theme_mode"] = _theme_mode

# ── Permission helpers — usable in any template ──
#   has_perm(role, module, action)  → single-module check (matrix-driven)
#   any_perm(role, *modules)        → True if ANY listed module is enabled
#                                      (used to show a nav SECTION header only when
#                                       at least one of its modules is visible).
from models.role_permissions import (
    has_perm as _has_perm,
    has_explicit_perm as _has_explicit_perm_fn,
    is_narrowly_scoped_to as _is_narrowly_scoped_to_fn,
    is_cosmetic_single_stage_role as _is_cosmetic_single_stage_role_fn,
    get_cached_sidebar_label as _sidebar_label,
    get_cached_page_title as _get_cached_page_title,
)


def _has_explicit_perm(role, module):
    """Template helper mirroring models.role_permissions.has_explicit_perm:
    True only when the matrix holds an explicit ENABLE row for (role, module),
    with admin always True. Used by the Admin Settings accordion so admin can
    grant a sub_admin individual admin modules via the Sub Admin Role tab."""
    role_val = getattr(role, "value", None) or str(role)
    return _has_explicit_perm_fn(role_val, module)


def _can_view_pricing(current_user):
    """Kept for old templates: the Pricing Visibility tab was merged into the
    Permission Matrix (2026-10-26) — now Ready to Sale's Pricing tick."""
    if current_user is None:
        return True
    return _can(current_user, "sales", "pricing")


def _can_set_price(current_user):
    """Kept for old templates: Ready to Sale's Pricing Add tick (2026-11-03)."""
    if current_user is None:
        return True
    return _can(current_user, "sales", "pricing_add")


def _any_perm(role, *modules):
    return any(_has_perm(role, m, "enable") for m in modules)


def _cosmetic_single_stage(role):
    """Template helper: models.role_permissions.is_cosmetic_single_stage_role
    (2026-10-27) — the sidebar's "Cosmetic User" test, same rule as
    routers/cosmetic.py _is_cosmetic_stage_role."""
    role_val = getattr(role, "value", None) or str(role)
    return _is_cosmetic_single_stage_role_fn(role_val)


def _narrowly_scoped_to(role, *modules):
    """Template helper mirroring models.role_permissions.is_narrowly_scoped_to
    — True if `role` was deliberately scoped down to at least one of
    `modules` (an explicit matrix row), OR has zero matrix configuration
    anywhere (unconfigured-role-defaults-to-narrow convention). False for a
    role that's configured elsewhere in the matrix but just never had these
    particular modules touched — e.g. distinguishing a genuinely narrow
    single-stage custom role from a broad one nobody scoped down (mirrors
    routers/cosmetic.py _is_cosmetic_stage_role)."""
    role_val = getattr(role, "value", None) or str(role)
    return _is_narrowly_scoped_to_fn(role_val, *modules)


from models.user import UserRole as _UserRole

_BUILTIN_ROLE_VALUES = {r.value for r in _UserRole}


def _role_allowed(role, *allowed_values):
    """Mirrors auth.dependencies.require_roles: matches an exact allowed value,
    or lets any custom (admin-created, non-builtin) role through — since those
    are governed by the Module Permission matrix, not this allow-list — unless
    the allow-list is admin-only. Use this instead of a raw
    `current_user.role.value in [...]` check in templates so custom roles
    (e.g. 'trc_manager') see the same buttons their matching backend
    `require_roles(...)` dependency already lets them use."""
    role_val = getattr(role, "value", None) or str(role)
    if role_val in allowed_values:
        return True
    if role_val not in _BUILTIN_ROLE_VALUES and set(allowed_values) != {"admin"}:
        return True
    return False


templates.env.globals["role_allowed"] = _role_allowed


def _support_email() -> str:
    """Support address for email-to-ticket (2026-12-17) — '' while it is off."""
    try:
        from services.email_inbox import support_address
        return support_address()
    except Exception:   # noqa: BLE001
        return ""


templates.env.globals["support_email"] = _support_email


def _resolve_module_key(path: str):
    """Match a request path against NAV_PAGE_TITLES by longest url prefix,
    returning the module_key (or None if no page in the nav list covers this
    path). Shared by _resolve_page_title and _breadcrumb_enabled below."""
    from routers.landing_pages import NAV_PAGE_TITLES  # deferred: avoids a
    # circular import, since routers/landing_pages.py imports `templates` from
    # this module at its own top level.
    best_key, best_len = None, -1
    for module_key, _nav_label, _default_title, url in NAV_PAGE_TITLES:
        u = url.rstrip("/") or "/"
        # Trailing-slash-tolerant, segment-boundary match: nav url "/qa/" must
        # cover both "/qa" and "/qa/uat" (bare "/qa" previously matched nothing,
        # so the permission matrix could never unlock it).
        if u == "/":
            matched = path == "/"
        else:
            matched = path == u or path.startswith(u + "/")
        if matched and len(u) > best_len:
            best_key, best_len = module_key, len(u)
    return best_key


def _resolve_page_title(path: str):
    """Admin-customised page title (Landing Pages tool) for the given request
    path. Returns None if no custom title is set, so callers fall back to the
    template's own {% block page_title %} default."""
    module_key = _resolve_module_key(path)
    if module_key is None:
        return None
    return _get_cached_page_title(module_key)


def _module_hidden(module_key: str) -> bool:
    """Master Data's Global Visibility toggle — True hides a module's sidebar
    entry from EVERY user, admin included (a separate layer from has_perm()/
    has_explicit_perm(), which always let admin through and are never
    consulted here). Takes a module_key directly, unlike breadcrumb_enabled
    (which resolves a request path), since base.html calls this with the
    same literal keys it already passes to has_perm()."""
    from models.role_permissions import get_cached_module_hidden
    return get_cached_module_hidden(module_key)


def _breadcrumb_enabled(path: str) -> bool:
    """Whether the breadcrumb trail should render for this request path.
    Default off (2026-10-15): hidden for any path not in NAV_PAGE_TITLES and
    for any page without an explicit "on" in Page Title Config."""
    from models.role_permissions import get_cached_breadcrumb_enabled
    module_key = _resolve_module_key(path)
    if module_key is None:
        return False
    return get_cached_breadcrumb_enabled(module_key)


templates.env.globals["has_perm"] = _has_perm


def _can(current_user, module, action="enable"):
    """Template helper (2026-10-25): {% if can(current_user, 'grn', 'add') %}.
    `module` may be one key or a list (allowed if any of them allows it).
    Admin always True. Actions: enable, add, upload, edit, delete, pricing.
    (The old app-wide Pricing Visibility tab was merged into Pricing, 2026-10-26.)"""
    if not current_user:
        return False
    role = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
    mods = (module,) if isinstance(module, str) else tuple(module)
    # 2026-11-03: when every route behind a module's tick also needs Pricing Add
    # (e.g. Parts Sales "add" = record a sale with its price), the button needs
    # it too — so {% if can(u, 'part_sales', 'add') %} hides New Parts Sale for
    # a role without Pricing Add, matching what the server would refuse.
    return any(_has_perm(role, m, action)
               and (action not in _price_bound_actions(m) or _has_perm(role, m, "pricing_add"))
               for m in mods)


_PRICE_BOUND = None


def _price_bound_actions(module):
    """Actions of `module` whose every mapped route also needs pricing_add."""
    global _PRICE_BOUND
    if _PRICE_BOUND is None:
        from auth.route_actions import ROUTE_ACTIONS
        seen: dict = {}
        for (meth, _path), entry in ROUTE_ACTIONS.items():
            if not entry or meth == "GET":
                continue
            mods_, act = entry
            acts = act if isinstance(act, tuple) else (act,)
            for m in ((mods_,) if isinstance(mods_, str) else mods_):
                for a in acts:
                    if a == "pricing_add":
                        continue
                    seen.setdefault((m, a), []).append("pricing_add" in acts)
        _PRICE_BOUND = {}
        for (m, a), flags in seen.items():
            if all(flags):
                _PRICE_BOUND.setdefault(m, set()).add(a)
    return _PRICE_BOUND.get(module, ())
# Actions: enable, add, upload, edit, delete, pricing, export (Download / Export, 2026-10-26).


templates.env.globals["can"] = _can
from services.po_pdf import TERMS_ON_DOCUMENTS as _TOD
templates.env.globals["terms_on_documents"] = _TOD   # policy pickers shown only when on (2026-12-10)


def _quick_add_menu(current_user):
    """Top-bar "+" menu items for this user (services/quick_add.py, 2026-11-08)."""
    from services.quick_add import quick_add_menu
    try:
        return quick_add_menu(current_user, _can, _has_perm, _module_hidden)
    except Exception:   # noqa: BLE001 — never break the top bar
        return []


templates.env.globals["quick_add_menu"] = _quick_add_menu


def _price_field_shown(current_user, module):
    """Show a price input when the role may see (Pricing View) or set (Pricing Add) it."""
    return _can(current_user, module, "pricing") or _can(current_user, module, "pricing_add")


def _price_input_attrs(current_user, module, value, placeholder=""):
    """Attributes for a price <input> (2026-11-03):
      View + Add -> editable, current value
      View only  -> read-only, current value
      Add only   -> editable, empty ("current price hidden"); blank keeps the stored value
    Use inside {% if price_field_shown(current_user, module) %}."""
    from markupsafe import Markup, escape
    view = _can(current_user, module, "pricing")
    add = _can(current_user, module, "pricing_add")
    val = "" if value is None else value
    if view and add:
        return Markup(f'value="{escape(val)}"' + (f' placeholder="{escape(placeholder)}"' if placeholder else ""))
    if view:
        return Markup(f'value="{escape(val)}" readonly tabindex="-1" style="background:#e9ecef" '
                      f'title="Your role cannot change prices (Pricing Add)"')
    if not add:
        return Markup('value="" disabled placeholder="—" title="Your role cannot see or set prices"')
    return Markup('value="" placeholder="Hidden — type a new price to change it" '
                  'title="Current price hidden (no Pricing View). Leave blank to keep it."')


templates.env.globals["price_field_shown"] = _price_field_shown
templates.env.globals["price_input_attrs"] = _price_input_attrs
templates.env.globals["has_explicit_perm"] = _has_explicit_perm
templates.env.globals["any_perm"] = _any_perm
templates.env.globals["narrowly_scoped_to"] = _narrowly_scoped_to
templates.env.globals["cosmetic_single_stage"] = _cosmetic_single_stage
templates.env.globals["can_view_pricing"] = _can_view_pricing
templates.env.globals["can_set_price"] = _can_set_price
templates.env.globals["breadcrumb_enabled"] = _breadcrumb_enabled
templates.env.globals["module_hidden"] = _module_hidden
templates.env.globals["sidebar_label"] = _sidebar_label
from services.software_terms import cached_pages as _terms_pages  # noqa: E402  Software Terms sidebar (2026-11-29)
templates.env.globals["terms_pages"] = _terms_pages
from utils.masking import mask_aadhaar as _mask_aadhaar  # noqa: E402  Aadhaar shown masked (2026-11-29)
templates.env.globals["mask_aadhaar"] = _mask_aadhaar
# Sidebar Alignment (2026-11-16): CSS order of each sidebar <li> — services/sidebar_layout.py
from services.sidebar_layout import sb_order as _sb_order  # noqa: E402
templates.env.globals["sb_order"] = _sb_order
templates.env.globals["resolve_page_title"] = _resolve_page_title

from models.qa_uat import get_cached_app_version as _get_cached_app_version
templates.env.globals["app_version"] = _get_cached_app_version

_ROLE_DISPLAY = {
    "admin": "Admin",
    "inventory_manager": "Inventory Manager",
    "iqc_inspector": "IQC Handler",
    "l1_engineer": "L1/L2 Engineer",
    "l2_engineer": "L2 Engineer",
    "l3_engineer": "L3/L4 Engineer",
    "qc_inspector": "QC Handler",
    "sales": "Sourcing Sales",
    "spare_parts_manager": "Parts Manager",
    "telecaller": "Telecaller Sales",
    "sales_manager": "Sales Manager",
}


def _prettify_role(val: str) -> str:
    """'trc_manager' → 'TRC Manager': words ≤3 chars uppercased, longer words title-cased."""
    return " ".join(w.upper() if len(w) <= 3 else w.capitalize() for w in val.replace("_", " ").split())


def _role_display(role):
    val = str(getattr(role, "value", role))
    return _ROLE_DISPLAY.get(val, _prettify_role(val))


templates.env.globals["role_display"] = _role_display


def _can_change_stage(user) -> bool:
    """Global top-bar "Change Stage" (2026-11-22, Pankaj): Admin, Inventory
    Manager and Production Manager only. Production Manager is not a
    built-in role, so it is matched by its name ('production_manager' / a
    custom role shown as "Production Manager") — role_allowed() would let
    every custom role through, which is wider than asked."""
    if not user:
        return False
    val = str(getattr(getattr(user, "role", None), "value", getattr(user, "role", "")) or "")
    if val in ("admin", "inventory_manager", "production_manager"):
        return True
    return _role_display(val).strip().lower() == "production manager"


def _change_stage_options():
    """Change Stage modal options: the Production Manager move list with
    "Pre-Sale QC" just before TRC Production (routers/stock.py)."""
    from models.device import DeviceStage as _DS
    from routers.stock import CHANGE_ENGINEER_STAGES
    out = []
    for s, label in CHANGE_ENGINEER_STAGES:
        if s == _DS.trc_production:
            out.append(("pre_sale_iqc", "Pre-Sale QC"))
        out.append((s.value, label))
    return out


templates.env.globals["can_change_stage"] = _can_change_stage
templates.env.globals["change_stage_options"] = _change_stage_options
templates.env.globals["ROLE_DISPLAY_MAP"] = _ROLE_DISPLAY

# ── Master Data dropdown options — usable in any template ──
#   master_options('category_key') → list of active option values, cache-backed
#   (see utils/master_data.py). Warmed at startup, refreshed on admin edits.
from utils.master_data import master_options as _master_options

templates.env.globals["master_options"] = _master_options


def _from_entity_options(current=None):
    """From Entity dropdown (2026-11-10): Master Data entities (fallback list
    when unset), minus the External Partner test entity; a record's / user's
    own value stays selectable even if it was later removed."""
    from utils.master_data import ENTITY_FALLBACK
    from models.master import EXTERNAL_PARTNER_TEST_ENTITY
    opts = [e for e in (_master_options("entity") or ENTITY_FALLBACK) if e != EXTERNAL_PARTNER_TEST_ENTITY]
    if current and current not in opts:
        opts.append(current)
    return opts


templates.env.globals["from_entity_options"] = _from_entity_options

# Quotation status flow, both kinds (2026-11-10): Added -> Negotiation -> Approved / Rejected / Expired
from utils.quote_numbers import QUOTE_STATUSES as _QS, QUOTE_STATUS_COLORS as _QSC
templates.env.globals["QUOTE_STATUSES"] = _QS
templates.env.globals["QUOTE_STATUS_COLORS"] = _QSC
# master_children('product_model_name', make) → that Make's model names (2026-11-06)
from utils.master_data import master_children as _master_children
templates.env.globals["master_children"] = _master_children

# grade_options() → [(enum value, admin-managed label)] for every Grade dropdown.
# Separate from master_options('grade') because that category holds display
# labels ("Grade A - Like New") which cannot be posted to the enum column.
from utils.grades import grade_options as _grade_options

templates.env.globals["grade_options"] = _grade_options

# flag_badge(device) → red FLAG badge (with tooltip) for a flagged device's
# Tag Number; renders nothing when the device isn't flagged. utils/flag.py.
from markupsafe import Markup as _Markup
from utils.flag import flag_badge_html as _flag_badge_html


def _flag_badge(device):
    return _Markup(_flag_badge_html(device)) if device is not None else ""


templates.env.globals["flag_badge"] = _flag_badge


# parts_badge(parts_badges, device_id) → the parts-changed icon after the Tag
# Number on pipeline pages. `parts_badges` is the {device_id: html} map a
# router builds with services/parts_changed.parts_badge_map(); a page whose
# router doesn't pass one simply renders nothing.
def _parts_badge(badges, device_id):
    if not badges or device_id is None:
        return ""
    try:
        html = badges.get(str(device_id))
    except AttributeError:
        return ""
    return _Markup(html) if html else ""


templates.env.globals["parts_badge"] = _parts_badge


# ── Dashboard View (2026-11-14, Pankaj) ─────────────────────────────────────
# One place for all 22 Option C dashboards: when the Permission Matrix's
# Dashboard View tick is off for the page's module, the dashboard data is left
# out of the response (services/dash_access.py); the page's own content then
# shows on its own (static/css/dash.css: a .dash with no .dash-kpis shows
# .dash-data and hides the View Data toggle).
_orig_template_response = templates.TemplateResponse


def _dash_aware_template_response(*args, **kwargs):
    try:
        ctx = args[1] if len(args) > 1 and isinstance(args[1], dict) else kwargs.get("context")
        from services.dash_access import dashboard_allowed, DASH_KEYS
        if isinstance(ctx, dict) and any(k in ctx for k in DASH_KEYS):
            req, user = ctx.get("request"), ctx.get("current_user")
            if req is not None and user is not None:
                if not dashboard_allowed(user, req.url.path):
                    for k in DASH_KEYS:
                        if k in ctx:
                            ctx[k] = []
                    ctx["dash_off"] = True
    except Exception:
        pass
    return _orig_template_response(*args, **kwargs)


templates.TemplateResponse = _dash_aware_template_response


# Models tab first (2026-12-09, Pankaj): on All Inventories and Ready for Sale
# Tags / Lots the Models tab opens first for everyone except the floor roles
# (L1/L2, L3/L4, Stress, Cosmetic, Final QC, Pre-Sale, RMA, Counter Sales),
# who keep the tag list first. Matched on the role name, so custom roles such
# as "iqc_and_l1l2repair" or "qc_or_stress" follow their work.
import re as _re_mf
_FLOOR_ROLE_RX = _re_mf.compile(r"(^|_)(l[1-4]|l1l2|l3l4|l1l2repair)(_|$|repair)|stress|cosmetic|final_?qc|^qc_inspector$|pre_?sale|(^|_)rma(_|$)|counter_sales")


def models_first(user) -> bool:
    role = str(getattr(getattr(user, "role", None), "value", getattr(user, "role", "")) or "").lower()
    return bool(role) and not _FLOOR_ROLE_RX.search(role)


templates.env.globals["models_first"] = models_first
