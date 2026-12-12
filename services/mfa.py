"""MFA / 2-Step Login (2026-11-29, Pankaj).

Authenticator-app codes (TOTP, RFC 6238 — Google / Microsoft Authenticator),
no email or SMS. Which roles must use it is a Master Data switch per role
(app_settings "mfa_roles", JSON list) — every role OFF by default.

- users.mfa_secret       the TOTP secret, encrypted with a key derived from
                         SECRET_KEY (a new SECRET_KEY means everyone re-scans)
- users.mfa_enabled      setup finished (QR scanned + first code confirmed)
- users.mfa_backup_codes JSON list of salted SHA-256 hashes; each code works once

Login with MFA: password OK → short-lived "mfa_pending" cookie (10 min) →
/auth/mfa (code) or /auth/mfa/setup (first time) → normal session.
"Remember this computer" sets an "mfa_trust" cookie for 30 days, tied to the
user's current secret, so an admin reset cancels it.
"""
import base64
import hashlib
import json
import secrets
from datetime import datetime, timedelta

from jose import JWTError, jwt

from config import SECRET_KEY

ISSUER = "OxyPC Inventory"


def _issuer() -> str:
    """Name shown in the authenticator app for a NEW enrolment: the White-label
    product name (2026-12-12). Codes already set up keep working either way."""
    from services import whitelabel
    return whitelabel.text(ISSUER)
SETTING_KEY = "mfa_roles"
PENDING_COOKIE = "mfa_pending"
TRUST_COOKIE = "mfa_trust"
PENDING_MINUTES = 10
TRUST_DAYS = 30
BACKUP_COUNT = 10


# ── role switches ─────────────────────────────────────────────────────────────
async def mfa_roles(db) -> list:
    from models.settings import AppSetting
    row = await db.get(AppSetting, SETTING_KEY)
    try:
        return [str(r) for r in json.loads(row.value)] if row and row.value else []
    except (ValueError, TypeError):
        return []


async def set_mfa_roles(db, roles, username: str):
    from models.settings import AppSetting
    row = await db.get(AppSetting, SETTING_KEY)
    val = json.dumps(sorted(set(roles)))
    if row is None:
        db.add(AppSetting(key=SETTING_KEY, value=val, description="Roles that must use 2-Step Login",
                          updated_by=username))
    else:
        row.value, row.updated_by = val, username


def role_value(user) -> str:
    return getattr(user.role, "value", None) or str(user.role)


async def requires_mfa(db, user) -> bool:
    return role_value(user) in await mfa_roles(db)


# ── secret encryption ─────────────────────────────────────────────────────────
def _fernet():
    from cryptography.fernet import Fernet
    key = base64.urlsafe_b64encode(hashlib.sha256(("mfa:" + SECRET_KEY).encode()).digest())
    return Fernet(key)


def encrypt_secret(raw: str) -> str:
    return _fernet().encrypt(raw.encode()).decode()


def decrypt_secret(enc: str):
    try:
        return _fernet().decrypt((enc or "").encode()).decode()
    except Exception:
        return None


# pyotp is imported inside the functions that need it, so a machine without it
# (before `pip install -r requirements.txt`) still logs in while no role uses MFA.
def new_secret() -> str:
    import pyotp
    return pyotp.random_base32()


def provisioning_uri(raw_secret: str, username: str) -> str:
    import pyotp
    return pyotp.TOTP(raw_secret).provisioning_uri(name=username, issuer_name=_issuer())


def qr_svg(uri: str) -> str:
    import segno
    return segno.make(uri, error="m").svg_inline(scale=5, border=2)


def verify_totp(raw_secret: str, code: str) -> bool:
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if not raw_secret or len(code) != 6:
        return False
    import pyotp
    return pyotp.TOTP(raw_secret).verify(code, valid_window=1)   # ±30 s for phone clock drift


# ── backup codes ──────────────────────────────────────────────────────────────
def _hash_backup(code: str, salt: str) -> str:
    return salt + "$" + hashlib.sha256((salt + code.replace("-", "").upper()).encode()).hexdigest()


def new_backup_codes():
    """(plain codes to show once, JSON of hashes to store)."""
    plain = [f"{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}" for _ in range(BACKUP_COUNT)]
    hashes = [_hash_backup(c, secrets.token_hex(8)) for c in plain]
    return plain, json.dumps(hashes)


def use_backup_code(user, code: str) -> bool:
    """True and removes the code when it matches one of the user's codes."""
    try:
        hashes = json.loads(user.mfa_backup_codes or "[]")
    except ValueError:
        return False
    for h in hashes:
        salt = h.split("$", 1)[0]
        if secrets.compare_digest(_hash_backup(code or "", salt), h):
            hashes.remove(h)
            user.mfa_backup_codes = json.dumps(hashes)
            return True
    return False


def backup_codes_left(user) -> int:
    try:
        return len(json.loads(user.mfa_backup_codes or "[]"))
    except ValueError:
        return 0


# ── short-lived cookies ───────────────────────────────────────────────────────
def _secret_tag(user) -> str:
    return hashlib.sha256((user.mfa_secret or "").encode()).hexdigest()[:12]


def pending_token(user) -> str:
    return jwt.encode({"sub": user.username, "purpose": "mfa",
                       "exp": datetime.utcnow() + timedelta(minutes=PENDING_MINUTES)}, SECRET_KEY, algorithm="HS256")


def read_pending(token: str):
    try:
        p = jwt.decode(token or "", SECRET_KEY, algorithms=["HS256"])
        return p.get("sub") if p.get("purpose") == "mfa" else None
    except JWTError:
        return None


def trust_token(user) -> str:
    return jwt.encode({"sub": user.username, "purpose": "mfa_trust", "t": _secret_tag(user),
                       "exp": datetime.utcnow() + timedelta(days=TRUST_DAYS)}, SECRET_KEY, algorithm="HS256")


def is_trusted(token: str, user) -> bool:
    try:
        p = jwt.decode(token or "", SECRET_KEY, algorithms=["HS256"])
    except JWTError:
        return False
    return (p.get("purpose") == "mfa_trust" and p.get("sub") == user.username
            and bool(user.mfa_enabled) and p.get("t") == _secret_tag(user))
