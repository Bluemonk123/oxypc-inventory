"""White-label settings (2026-12-12, Pankaj).

One place for everything that changes when this application is set up for a
different company on its own server: the registered company, the brand names,
the logos and the installable app's name. Stored in the generic app_settings
table (keys wl_*), so there is no schema change. Every value has today's
OxyPC value as its default, so an installation that never opens the page
looks exactly as before.

Step 1 (this file + routers/whitelabel.py): the page saves the values.
Step 2 (later): screens, documents and messages read them through get().
"""
import os
import time
import uuid

from sqlalchemy import select

from config import UPLOADS_DIR

BRAND_DIR = os.path.join(UPLOADS_DIR, "brand")
PREFIX = "wl_"

# The main entity of this installation (2026-12-12): default entity for a tag
# mapped to a GRN, "Sold to …" on GRN Records, and the first entity on a new
# server. A new company's server sets OXYPC_PRIMARY_ENTITY once at install so
# even the very first start seeds its own entity, not OxyPC's.
PRIMARY_ENTITY_DEFAULT = (os.environ.get("OXYPC_PRIMARY_ENTITY") or "").strip() or "OxyPC Computers"
OWN_INSTALL = PRIMARY_ENTITY_DEFAULT == "OxyPC Computers"   # False on another company's server

# key, label, default, max length, help
COMPANY = [
    ("company_name", "Registered company name", "OxyPC Computers Private Limited", 200, "Legal name, as on GST registration."),
    ("company_address", "Registered address", "", 500, ""),
    ("company_gstin", "GSTIN", "", 20, ""),
    ("company_state", "State", "", 100, ""),
    ("company_phone", "Phone", "", 50, ""),
    ("company_email", "Email", "", 100, ""),
    ("company_website", "Website", "", 120, "Shown in footers and emails."),
    ("primary_entity", "Main entity", PRIMARY_ENTITY_DEFAULT, 50,
     "Must match an Entity in Master Data. Default entity for new stock and the “Sold to …” choice on GRN Records."),
]
BRAND = [
    ("product_name", "Product name", "OxyPC Inventory Lifecycle", 60, "Login screen, sidebar, document footers."),
    ("short_name", "Short name", "OxyPC", 20, "Browser tab titles, the [tag] in email subjects, download file names."),
    ("team_name", "Sign-off name", "OxyPC Team", 60, "“Regards, …” at the end of messages sent to customers."),
    ("assistant_name", "Assistant name", "OxyPC Assistant", 40, "The chat helper's name."),
]
APP = [
    ("app_name", "App name", "Inventory Lifecycle", 45, "Name under the icon after “Install app”."),
    ("app_short_name", "App short name", "Inventory Lifecycle", 30, "Used where the full name does not fit."),
]
TEXT_FIELDS = COMPANY + BRAND + APP

# key, label, help, allowed image types
IMAGES = [
    ("logo_light", "Logo for light backgrounds", "Top bar on phones and tablets. PNG / JPG / WEBP, up to 2 MB."),
    ("logo_dark", "Logo for dark backgrounds", "Sidebar header and the login badge. PNG / JPG / WEBP, up to 2 MB."),
    ("icon", "Browser tab icon", "Small square mark, 64 × 64 or larger. PNG. Also used wherever no logo is set."),
    ("app_icon", "Installable app icon", "Square, 512 × 512. PNG."),
]
IMAGE_KEYS = {k for k, _l, _h in IMAGES}
PNG_ONLY = {"icon", "app_icon"}
MAX_BYTES = 2 * 1024 * 1024
_SIGS = {b"\x89PNG\r\n\x1a\n": ".png", b"\xff\xd8\xff": ".jpg", b"RIFF": ".webp"}
_MEDIA = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp"}

DEFAULTS = {k: d for k, _l, d, _n, _h in TEXT_FIELDS}
LIMITS = {k: n for k, _l, _d, n, _h in TEXT_FIELDS}
_CACHE = {"at": 0.0, "values": None}


def owners() -> set:
    """Usernames allowed on the page when OXYPC_OWNER_USERS is set (comma list).
    Not set = every admin."""
    return {u.strip().lower() for u in (os.environ.get("OXYPC_OWNER_USERS") or "").split(",") if u.strip()}


def may_manage(user) -> bool:
    role = getattr(getattr(user, "role", None), "value", getattr(user, "role", None))
    if str(role or "").lower() != "admin":
        return False
    own = owners()
    return not own or (getattr(user, "username", "") or "").lower() in own


def _ext(data: bytes):
    for sig, ext in _SIGS.items():
        if data.startswith(sig):
            if ext == ".webp" and data[8:12] != b"WEBP":
                return None
            return ext
    return None


def image_problem(kind: str, data: bytes, filename: str):
    """None when the upload is an allowed image of 2 MB or less."""
    if not data:
        return "The file is empty."
    if len(data) > MAX_BYTES:
        return f"'{filename}' is larger than 2 MB."
    ext = _ext(data)
    if ext is None:
        return f"'{filename}' is not a PNG, JPG or WEBP image."
    if kind in PNG_ONLY and ext != ".png":
        return f"'{filename}' must be a PNG image."
    return None


def _ver(rel: str) -> str:
    """Stable cache-buster from the saved file name (its upload time)."""
    import re
    m = re.search(r"_(\d{9,})_", rel or "")
    return m.group(1) if m else "1"


NEUTRAL_IMAGES = {"icon": "/static/img/neutral-mark.png", "app_icon": "/static/app/neutral-192.png"}


_FILES = {}        # image kind -> saved file ("brand/…"), filled by get()
_LOGO_CACHE = {}   # path -> (mtime, bytes)


def email_logo():
    """(bytes, "png" | "jpeg") of the brand logo for e-mails, or None (2026-12-13).
    The uploaded logo for light backgrounds, else the tab icon, else the app
    icon; with nothing uploaded, the built-in mark. WEBP is skipped: many mail
    programs do not show it."""
    from config import BASE_DIR
    paths = []
    for k in ("logo_light", "icon", "app_icon"):
        rel = _FILES.get(k) or ""
        if rel.startswith("brand/") and ".." not in rel:
            paths.append(os.path.join(UPLOADS_DIR, rel))
    # built-in: the box mark of the login page and the app icon; another company's server gets the plain mark
    paths.append(os.path.join(BASE_DIR, "static", "app", "icon-192.png") if OWN_INSTALL
                 else os.path.join(BASE_DIR, "static", "img", "neutral-mark.png"))
    for path in paths:
        sub_type = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg"}.get(os.path.splitext(path)[1].lower())
        try:
            if not sub_type or not os.path.isfile(path):
                continue
            mt = os.path.getmtime(path)
            hit = _LOGO_CACHE.get(path)
            if not hit or hit[0] != mt:
                with open(path, "rb") as fh:
                    _LOGO_CACHE[path] = hit = (mt, fh.read())
            return hit[1], sub_type
        except OSError:
            continue
    return None


async def stored(db) -> dict:
    """Only what has been saved: {key: value} without the wl_ prefix."""
    from models.settings import AppSetting
    rows = (await db.execute(select(AppSetting.key, AppSetting.value)
                             .where(AppSetting.key.like(PREFIX + "%")))).all()
    return {k[len(PREFIX):]: (v or "") for k, v in rows}


async def get(db, fresh: bool = False) -> dict:
    """Every setting with its default filled in, plus <image>_url ('' = the
    built-in OxyPC image is still used). Cached for a minute."""
    if not fresh and _CACHE["values"] is not None and time.time() - _CACHE["at"] < 60:
        return dict(_CACHE["values"])
    saved = await stored(db)
    out = {k: (saved.get(k) or "").strip() or d for k, d in DEFAULTS.items()}
    for k in IMAGE_KEYS:
        out[k + "_url"] = f"/brand/asset/{k}?v={_ver(saved[k])}" if saved.get(k) else ""
    # Another company's server with nothing uploaded yet (2026-12-13): a plain box
    # mark, never OxyPC's logo. The page still shows these as "Built-in".
    if not OWN_INSTALL:
        for k, path in NEUTRAL_IMAGES.items():
            out[k + "_url"] = out[k + "_url"] or path
    _FILES.clear()
    _FILES.update({k: saved.get(k) or "" for k in IMAGE_KEYS})
    _CACHE["at"], _CACHE["values"] = time.time(), dict(out)
    return out


def forget_cache():
    _CACHE["values"] = None


# ── Step 2: what screens, documents and messages read (2026-12-12) ───────────
_LIVE = {"values": None}


async def load(db):
    """Fill the in-process copy (startup, and after every save). One worker
    process (Dockerfile --workers 1), so this copy is always current."""
    _LIVE["values"] = await get(db, fresh=True)


def current() -> dict:
    """Sync read for templates and plain functions; defaults until load() ran."""
    if _LIVE["values"] is None:
        out = dict(DEFAULTS)
        out.update({k + "_url": ("" if OWN_INSTALL else NEUTRAL_IMAGES.get(k, "")) for k in IMAGE_KEYS})
        return out
    return _LIVE["values"]


def is_default() -> bool:
    c = current()
    return all(c.get(k) == d for k, d in DEFAULTS.items())


def text(s) -> str:
    """Swap the built-in names inside a piece of text for this installation's
    ("Dashboard — OxyPC" → "Dashboard — Acme"). Unchanged when nothing is customised."""
    s = "" if s is None else str(s)
    if "OxyPC" not in s or is_default():
        return s
    c = current()
    for old, key in (("OxyPC Inventory Lifecycle", "product_name"), ("OxyPC Assistant", "assistant_name"),
                     ("OxyPC Team", "team_name"), ("OxyPC Computers Private Limited", "company_name"),
                     ("OxyPC Computers", "company_name"), ("OxyPC Inventory", "product_name")):
        s = s.replace(old, c[key])
    return s.replace("OxyPC", c["short_name"])


def deep(obj):
    """text() over every string inside lists / tuples / dicts (manual content).
    Returns the same object untouched when nothing is customised."""
    if is_default():
        return obj
    if isinstance(obj, str):
        return text(obj)
    if isinstance(obj, dict):
        return {k: deep(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return type(obj)(deep(v) for v in obj)
    return obj


def file_tag() -> str:
    """Short name safe for a file name: "Acme Corp" → "Acme_Corp"."""
    import re
    return re.sub(r"[^A-Za-z0-9]+", "_", current()["short_name"]).strip("_") or "App"


def primary_entity() -> str:
    return current().get("primary_entity") or PRIMARY_ENTITY_DEFAULT


def primary_entity_label() -> str:
    from utils.entity_labels import entity_label
    return entity_label(primary_entity())


class Brand:
    """Jinja global `site_brand` (not `brand`: pages pass their own `brand` variable):
    site_brand.short_name, site_brand.product_name, site_brand.icon_url …"""
    def __getattr__(self, name):
        if name == "primary_entity_label":
            return primary_entity_label()
        return current().get(name, "")


async def _set(db, key, value, username):
    from models.settings import AppSetting
    full = PREFIX + key
    row = (await db.execute(select(AppSetting).where(AppSetting.key == full))).scalar_one_or_none()
    if row is None:
        db.add(AppSetting(key=full, value=value, updated_by=username, description="White-label setting"))
    else:
        row.value, row.updated_by = value, username


async def save_texts(db, values: dict, username) -> dict:
    """Save the text fields; returns {key: (old, new)} for what changed.
    A value equal to the default is stored as '' (= use the default)."""
    saved = await stored(db)
    changed = {}
    for k, d in DEFAULTS.items():
        if k not in values:
            continue
        new = (values.get(k) or "").strip()[:LIMITS[k]]
        if new == d:
            new = ""
        old = saved.get(k, "")
        if new != old:
            await _set(db, k, new, username)
            changed[k] = (old or d, new or d)
    return changed


async def save_image(db, kind: str, data: bytes, username) -> str:
    os.makedirs(BRAND_DIR, exist_ok=True)
    name = f"{kind}_{int(time.time())}_{uuid.uuid4().hex[:6]}{_ext(data)}"
    with open(os.path.join(BRAND_DIR, name), "wb") as fh:
        fh.write(data)
    await _set(db, kind, "brand/" + name, username)
    return "brand/" + name


async def clear_image(db, kind: str, username):
    """Back to the built-in image. The uploaded file is kept on disk."""
    await _set(db, kind, "", username)


async def image_file(db, kind: str):
    """(absolute path, media type) of a saved brand image, or None."""
    if kind not in IMAGE_KEYS:
        return None
    rel = (await stored(db)).get(kind) or ""
    if not rel.startswith("brand/") or ".." in rel:
        return None
    path = os.path.join(UPLOADS_DIR, rel)
    ext = os.path.splitext(path)[1].lower()
    if ext not in _MEDIA or not os.path.isfile(path):
        return None
    return path, _MEDIA[ext]
