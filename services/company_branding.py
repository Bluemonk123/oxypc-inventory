"""Company logo, invoice Payment Terms and Bank Details (2026-12-01 / -02, Pankaj).

Kept in the generic app_settings table (no schema change), one row each per
company: company_logo:<company id> = path under uploads/ ; company_terms:<id>
= Payment Terms text; company_bank:<id> = Bank Details as JSON (Bank Name,
Account Number, Account Holder, Account Type, IFSC). The logo file lives in uploads/company_logos/ (the
uploads folder is a Docker bind mount, so it survives rebuilds).
"""
import os
import time
import uuid

from sqlalchemy import select

from config import UPLOADS_DIR

LOGO_DIR = os.path.join(UPLOADS_DIR, "company_logos")
LOGO_MAX_BYTES = 2 * 1024 * 1024
_SIGS = {b"\x89PNG\r\n\x1a\n": ".png", b"\xff\xd8\xff": ".jpg", b"RIFF": ".webp"}


def _key(kind, company_id):
    return f"company_{kind}:{company_id}"


async def _get(db, key):
    from models.settings import AppSetting
    return (await db.execute(select(AppSetting.value).where(AppSetting.key == key))).scalar()


async def _set(db, key, value, username):
    from models.settings import AppSetting
    row = (await db.execute(select(AppSetting).where(AppSetting.key == key))).scalar_one_or_none()
    if value in (None, ""):
        if row is not None:
            await db.delete(row)
        return
    if row is None:
        db.add(AppSetting(key=key, value=value, updated_by=username,
                          description="Company Setting: logo / invoice Payment Terms"))
    else:
        row.value, row.updated_by = value, username


async def branding(db, company_id, inline=False) -> dict:
    """{logo_url, payment_terms} for a company ('' when not set). inline=True
    gives the logo as a data: URI (the invoice prints it with no extra
    request, so it also works when the page is saved or printed to PDF)."""
    if not company_id:
        return {"logo_url": "", "payment_terms": "", "bank": {}}
    logo = await _get(db, _key("logo", company_id)) or ""
    url = ("/uploads/" + logo) if logo else ""
    if logo and inline:
        url = _data_uri(logo) or url
    return {"logo_url": url, "payment_terms": await _get(db, _key("terms", company_id)) or "",
            "bank": await bank_details(db, company_id)}


# Bank Details (2026-12-02, Pankaj): printed in the Tax Invoice's bottom box.
BANK_FIELDS = (("bank_name", "Bank Name", 100), ("account_number", "Account Number", 34),
               ("account_holder", "Account Holder", 120), ("account_type", "Account Type", 40),
               ("ifsc", "IFSC Code", 11))
ACCOUNT_TYPES = ("Current", "Savings", "Cash Credit", "Overdraft")


async def bank_details(db, company_id) -> dict:
    """{bank_name, account_number, account_holder, account_type, ifsc} — only the
    filled ones; {} when none are set."""
    import json
    raw = await _get(db, _key("bank", company_id)) if company_id else None
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    return {k: str(data[k]).strip() for k, _l, _n in BANK_FIELDS if str(data.get(k) or "").strip()}


async def save_bank(db, company_id, values: dict, username):
    """values: field -> text (cut to length; IFSC upper-cased). All empty = removed."""
    import json
    clean = {}
    for k, _label, n in BANK_FIELDS:
        v = " ".join(str(values.get(k) or "").split())[:n]
        if k == "ifsc":
            v = v.replace(" ", "").upper()
        if k == "account_number":
            v = v.replace(" ", "")
        if v:
            clean[k] = v
    await _set(db, _key("bank", company_id), json.dumps(clean) if clean else "", username)


def _data_uri(rel: str) -> str:
    import base64
    path = os.path.realpath(os.path.join(UPLOADS_DIR, rel))
    if not path.startswith(os.path.realpath(LOGO_DIR) + os.sep) or not os.path.isfile(path):
        return ""
    with open(path, "rb") as fh:
        data = fh.read(LOGO_MAX_BYTES + 1)
    ext = _ext(data)
    if not ext or len(data) > LOGO_MAX_BYTES:
        return ""
    mime = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp"}[ext]
    return f"data:{mime};base64," + base64.b64encode(data).decode()


def logo_problem(data: bytes, filename: str) -> str | None:
    """None if the upload is a PNG / JPG / WEBP image of 2 MB or less."""
    if not data:
        return "The logo file is empty."
    if len(data) > LOGO_MAX_BYTES:
        return "The logo is larger than 2 MB."
    if _ext(data) is None:
        return f"'{filename}' is not a PNG, JPG or WEBP image."
    return None


def _ext(data: bytes):
    for sig, ext in _SIGS.items():
        if data.startswith(sig):
            if ext == ".webp" and data[8:12] != b"WEBP":
                return None
            return ext
    return None


async def save_logo(db, company_id, data: bytes, username) -> str:
    os.makedirs(LOGO_DIR, exist_ok=True)
    name = f"{company_id}_{int(time.time())}_{uuid.uuid4().hex[:6]}{_ext(data)}"
    with open(os.path.join(LOGO_DIR, name), "wb") as fh:
        fh.write(data)
    rel = "company_logos/" + name
    await _set(db, _key("logo", company_id), rel, username)
    return rel


async def remove_logo(db, company_id, username):
    await _set(db, _key("logo", company_id), "", username)


async def save_terms(db, company_id, text, username):
    await _set(db, _key("terms", company_id), (text or "").strip()[:2000], username)
