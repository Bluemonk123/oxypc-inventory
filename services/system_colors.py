"""System Colors (2026-11-08, Pankaj) — Admin → Master Data → System Colors.

The app's main colours as named tokens, each with a Light and a Dark value.
Defaults are the Design System v2.6 colours (chapter 02). An admin can change
any value; the change applies to every user as soon as it is saved, and
"Reset to Design System" brings the defaults back.

Storage: one AppSetting row, key ``system_colors``, value = JSON
``{"<token>": {"light": "#rrggbb", "dark": "#rrggbb"}, ...}`` holding only the
values that differ from the defaults (no schema change). The admin's default
mode for users is AppSetting ``theme_default_mode`` ("light" / "dark"); each
user can flip Light / Dark for themselves (cookie ``oxy_theme``).

base.html renders ``system_colors_css()`` right after app.css: CSS variables
for both modes, plus Bootstrap overrides for any semantic colour that was
changed. ``theme_mode(request)`` gives the mode for ``<html data-bs-theme>``.
"""
from __future__ import annotations

import json
import re

SETTING_KEY = "system_colors"
MODE_KEY = "theme_default_mode"
COOKIE = "oxy_theme"

# (key, label, group, css variables, light default, dark default, where it is used)
# Dark defaults lifted for readability (2026-12-08, Pankaj): page darkest, sidebar + top bar a
# step up, cards a step above that (static/css/dark.css draws the borders between them).
TOKENS = [
    # ── Brand and surfaces ──────────────────────────────────────────────────
    ("navy", "Bluemonk Navy", "brand", ["--brand-blue"], "#0e3a7a", "#2b5a9e",
     "Active main tab, filter bar, card titles, page header band"),
    ("page_bg", "Page background", "brand", ["--oxy-page-bg"], "#e9edf3", "#000000",
     "Behind all content"),
    ("surface", "Card and field background", "brand", ["--oxy-surface"], "#ffffff", "#1c232c",
     "Cards, table rows, filter fields, top bar"),
    ("light", "Light panel", "brand", ["--oxy-light"], "#e9edf3", "#343a40",
     "Card header under tabs, light panels"),
    ("sky", "Card header", "brand", ["--oxy-sky"], "#d9ebf6", "#343a40",
     "Global card header background"),
    ("border", "Borders", "brand", ["--oxy-border"], "#e9edf3", "#343a40",
     "Field and card borders"),
    ("text", "Text", "brand", ["--oxy-text-main"], "#0b1220", "#e4e7eb",
     "Body text, table cells, form fields"),
    ("disabled", "Disabled", "brand", ["--oxy-disabled"], "#d8d8d8", "#343a40",
     "Every disabled button"),
    # ── Sidebar = the A2 design (2026-12-02): light green menu, dark forest
    # green logo bar, green hover, navy selected item (2026-12-04 defaults).
    ("sidebar_bg", "Sidebar background", "sidebar", ["--sidebar-bg"], "#eaf5ee", "#161b22",
     "Sidebar menu (the footer is a shade of it)"),
    ("sidebar_text", "Sidebar text", "sidebar", ["--sidebar-text"], "#0b1220", "#e4e7eb",
     "Sidebar links"),
    ("sidebar_header", "Sidebar header", "sidebar", ["--oxy-sidebar-header"], "#0a5c2b", "#0f6e34",
     "Logo bar at the top of the sidebar"),
    ("sidebar_hover", "Sidebar hover and section names", "sidebar", ["--sidebar-hover"], "#129042", "#3d8bfd",
     "Hovered link (fill and triangle), section names and their bars"),
    ("sidebar_active", "Sidebar selected item", "sidebar", ["--sidebar-active"], "#0e3a7a", "#2b5a9e",
     "Selected link (gradient and its triangle)"),
    # ── Status: Bootstrap semantic colours (buttons, badges, text, backgrounds)
    ("primary", "Neutral", "semantic", ["--bs-primary"], "#1d4ed8", "#3d8bfd",
     "Main actions (Add, Save, Apply), links"),
    ("success", "Success", "semantic", ["--bs-success", "--oxy-text"], "#129042", "#2fb463",
     "Save, Ready to Sell, done"),
    ("warning", "Warning", "semantic", ["--bs-warning"], "#ffc107", "#ffcd39",
     "Pending, GRN, row-count badge"),
    ("danger", "Danger", "semantic", ["--bs-danger"], "#c62f3e", "#f0717c",
     "Delete, failures, PNA"),
    ("info", "Info", "semantic", ["--bs-info"], "#0dcaf0", "#3dd5f3",
     "Stock In, TRC Production"),
    ("secondary", "Secondary and muted text", "semantic", ["--bs-secondary", "--mcd-accent", "--oxy-muted"], "#5c636a", "#a9b3c1",
     "Neutral, Inactive, Cancel, helper text, model card accent"),
    ("tile_tint", "Tint tile colour", "semantic", ["--oxt-tint"], "#d63384", "#d63384",
     "Every light (tint) summary tile: wash, left border, icon and number"),
    # ── Accents: brand greens and the colours tiles, tags and icons use ─────
    ("oxy_forest", "Forest green", "accent", ["--oxy-forest"], "#129042", "#2fb463",
     "Profit figures, solid green fills"),
    ("oxy_mint", "Mint", "accent", ["--oxy-mint"], "#e8f5e6", "#17301b",
     "Green tile and label backgrounds"),
    ("orange", "Orange", "accent", ["--oxy-orange"], "#c2410c", "#f08a4b",
     "Needs attention: alerts header, due and in-repair accents"),
    ("teal", "Teal", "accent", ["--oxy-teal"], "#0a7890", "#3bb3cc",
     "Info text and outlines, detail-sent and server accents"),
    ("purple", "Purple", "accent", ["--oxy-purple"], "#6f42c1", "#a98eda",
     "Assistant, returnable and mini-PC accents"),
]
GROUPS = [("brand", "Brand and surfaces"), ("sidebar", "Sidebar"),
          ("semantic", "Status (buttons, badges, states)"), ("accent", "Accents (tiles, tags, icons)")]
# Bootstrap status colours only (the tint tile colour sits in the same group on the page).
SEMANTIC = [t[0] for t in TOKENS if t[2] == "semantic" and t[0] != "tile_tint"]
DEFAULTS = {t[0]: {"light": t[4], "dark": t[5]} for t in TOKENS}

# Design System reference (read-only, shown in the slim right panel).
DESIGN_REFERENCE = [(label, [(t[1], t[4]) for t in TOKENS if t[2] == key]) for key, label in GROUPS]

# Colours with no token (fixed in the code) — shown under the live colours in
# the right panel of System Colors. Kept short (2026-12-12): the summary-tile
# fills a page passes by hand, and the money colours.
FIXED_REFERENCE = [
    # The four tint-tile options (2026-12-13, Pankaj): kept here to remember them. "Tint tile colour"
    # above is the default; a page picks another with class oxt-tint-a / -b / -c / -d (theme-a2.css).
    ("Tint tile options", [("A · Blue (Laptop)", "#0d6efd"), ("B · Green (Desktop)", "#0f7a37"),
                           ("C · Pink (Router)", "#d63384"), ("D · Grey (Printer)", "#495057")]),
    ("Filled tile colours", [("Blue", "#0d6efd"), ("Green", "#0f7a37"), ("Orange", "#fd7e14"),
                             ("Red", "#dc3545"), ("Teal", "#0aa2c0"), ("Purple", "#6f42c1")]),
    ("Money", [("Profit", "#129042"), ("Loss", "#d63031"), ("Break-even", "#6b6b6b")]),
]

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")

# In-memory cache (single uvicorn worker; reloaded at startup, after a save
# and by the periodic cache refresh in main.py).
_STATE = {"overrides": {}, "default_mode": "light", "css": None}


def valid_hex(v: str) -> bool:
    return bool(v) and bool(_HEX.match(v))


def current_values() -> dict:
    """Effective {token: {"light", "dark"}} = defaults + saved overrides."""
    out = {}
    ov = _STATE["overrides"]
    for k, d in DEFAULTS.items():
        o = ov.get(k, {})
        out[k] = {"light": o.get("light", d["light"]).lower(), "dark": o.get("dark", d["dark"]).lower()}
    return out


def default_mode() -> str:
    return _STATE["default_mode"]


def apply_loaded(raw_json: str | None, mode: str | None) -> None:
    """Put DB values into the cache (also used after a save)."""
    ov = {}
    if raw_json:
        try:
            data = json.loads(raw_json)
            for k, v in (data or {}).items():
                if k in DEFAULTS and isinstance(v, dict):
                    keep = {m: v[m].lower() for m in ("light", "dark")
                            if valid_hex(v.get(m, "")) and v[m].lower() != DEFAULTS[k][m].lower()}
                    if keep:
                        ov[k] = keep
        except (ValueError, TypeError, AttributeError):
            ov = {}
    _STATE["overrides"] = ov
    _STATE["default_mode"] = mode if mode in ("light", "dark") else "light"
    _STATE["css"] = None


def overrides_json(values: dict) -> str:
    """JSON of the values that differ from the defaults (what gets saved)."""
    ov = {}
    for k, d in DEFAULTS.items():
        v = values.get(k, {})
        keep = {m: v[m].lower() for m in ("light", "dark")
                if valid_hex(v.get(m, "")) and v[m].lower() != d[m].lower()}
        if keep:
            ov[k] = keep
    return json.dumps(ov, separators=(",", ":"))


def _rgb(h: str) -> str:
    h = h.lstrip("#")
    return f"{int(h[0:2], 16)}, {int(h[2:4], 16)}, {int(h[4:6], 16)}"


def _vars(values: dict, mode: str) -> str:
    parts = []
    for key, _l, _g, css_vars, *_ in TOKENS:
        val = values[key][mode]
        for var in css_vars:
            parts.append(f"{var}:{val}")
        if key in SEMANTIC:
            parts.append(f"--bs-{key}-rgb:{_rgb(val)}")
    # Bootstrap's own page colours follow the tokens too.
    parts.append(f"--bs-body-color:{values['text'][mode]}")
    parts.append(f"--bs-body-bg:{values['surface'][mode]}")
    parts.append(f"--bs-border-color:{values['border'][mode]}")
    return ";".join(parts)


def _semantic_overrides(values: dict) -> str:
    """Bootstrap compiles button colours as fixed values, so a changed semantic
    colour also needs its .btn-* rules redefined (only for changed ones)."""
    css = []
    for key in SEMANTIC:
        for mode in ("light", "dark"):
            if values[key][mode] == DEFAULTS[key][mode].lower():
                continue
            c = values[key][mode]
            sel = ":root:not([data-bs-theme=dark])" if mode == "light" else "[data-bs-theme=dark]"
            css.append(
                f"{sel} .btn-{key}{{--bs-btn-bg:{c};--bs-btn-border-color:{c};"
                f"--bs-btn-hover-bg:color-mix(in srgb,{c} 85%,#000);--bs-btn-hover-border-color:color-mix(in srgb,{c} 80%,#000);"
                f"--bs-btn-active-bg:color-mix(in srgb,{c} 78%,#000);--bs-btn-active-border-color:color-mix(in srgb,{c} 72%,#000);"
                f"--bs-btn-disabled-bg:{c};--bs-btn-disabled-border-color:{c}}}"
                f"{sel} .btn-outline-{key}{{--bs-btn-color:{c};--bs-btn-border-color:{c};--bs-btn-hover-bg:{c};"
                f"--bs-btn-hover-border-color:{c};--bs-btn-active-bg:{c};--bs-btn-active-border-color:{c};"
                f"--bs-btn-disabled-color:{c};--bs-btn-disabled-border-color:{c}}}"
            )
    return "".join(css)


def css() -> str:
    """The <style> body base.html renders after app.css (cached)."""
    if _STATE["css"] is None:
        v = current_values()
        _STATE["css"] = (f":root,[data-bs-theme=light]{{{_vars(v, 'light')}}}"
                         f"[data-bs-theme=dark]{{{_vars(v, 'dark')}}}"
                         + _semantic_overrides(v))
    return _STATE["css"]


def value(key: str, mode: str = "light") -> str:
    """Current value of one system colour ("#rrggbb"), for places that cannot use
    a CSS variable: e-mails, PDFs, charts (2026-12-13). Unknown key -> black."""
    try:
        return current_values()[key][mode]
    except KeyError:
        return "#000000"


def var(key: str, fallback: str | None = None) -> str:
    """CSS for one system colour, for HTML built in Python: "var(--bs-danger, #c62f3e)".
    Follows the theme and the System Colors page (2026-12-13)."""
    for k, _l, _g, css_vars, light, *_ in TOKENS:
        if k == key:
            return f"var({css_vars[0]}, {fallback or light})"
    return fallback or "#000000"


def rgb(key: str, mode: str = "light") -> tuple:
    """value() as an (r, g, b) tuple, for PDF libraries."""
    h = value(key, mode).lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def print_css() -> str:
    """The system colours as CSS variables, light values only: for printed
    documents and pages that have no dark theme (login, partner portal)."""
    v = current_values()
    return ":root{" + ";".join(f"{var}:{v[key]['light']}" for key, _l, _g, css_vars, *_ in TOKENS for var in css_vars) + "}"


def theme_mode(request) -> str:
    """Mode for <html data-bs-theme>: the user's own choice (cookie), else the
    admin's default."""
    try:
        c = (request.cookies.get(COOKIE) or "").lower()
    except Exception:   # noqa: BLE001 — templates without a request
        c = ""
    return c if c in ("light", "dark") else _STATE["default_mode"]


async def load_system_colors_to_cache(db) -> None:
    from sqlalchemy import select
    from models.settings import AppSetting
    rows = (await db.execute(select(AppSetting).where(AppSetting.key.in_([SETTING_KEY, MODE_KEY])))).scalars().all()
    by = {r.key: r.value for r in rows}
    apply_loaded(by.get(SETTING_KEY), by.get(MODE_KEY))
