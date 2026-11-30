"""Email (SMTP / Microsoft 365) settings kept in the database (2026-11-30).

Why: in the Docker setup the Email tab used to write the settings into the
.env file *inside the app container*. Every push rebuilds that container, so
the saved mailbox quietly disappeared and emails stopped. Now the settings
live in one AppSetting row ("email_settings", JSON) and are put back into
os.environ at every start-up, so they survive rebuilds on every server.

- Only services.env_settings.EDITABLE_KEYS are stored.
- The password / client secret are encrypted with a key derived from this
  server's SECRET_KEY. A copy of the database on another server (staging,
  a laptop) cannot read them, so it cannot send as the production mailbox.
- Values already in .env still work: a key is taken from the database only
  when the database has saved it.
"""
import base64
import hashlib
import json
import os

from sqlalchemy import select

from config import SECRET_KEY
from services.env_settings import EDITABLE_KEYS

SETTING_KEY = "email_settings"
_ENC_PREFIX = "enc:"


def _is_secret(key: str) -> bool:
    return key.endswith("_PASSWORD") or key.endswith("_CLIENT_SECRET")


def _fernet():
    from cryptography.fernet import Fernet
    key = base64.urlsafe_b64encode(hashlib.sha256(("email:" + (SECRET_KEY or "")).encode()).digest())
    return Fernet(key)


def _encrypt(raw: str) -> str:
    return _ENC_PREFIX + _fernet().encrypt(raw.encode()).decode()


def _decrypt(stored: str):
    """The plain value, or None when it was encrypted on another server."""
    if not stored.startswith(_ENC_PREFIX):
        return stored
    try:
        return _fernet().decrypt(stored[len(_ENC_PREFIX):].encode()).decode()
    except Exception:
        return None


async def _row(db):
    from models.settings import AppSetting
    return (await db.execute(select(AppSetting).where(AppSetting.key == SETTING_KEY))).scalar_one_or_none()


def _stored(row) -> dict:
    try:
        data = json.loads(row.value or "{}") if row else {}
    except (TypeError, ValueError):
        data = {}
    return {k: v for k, v in data.items() if k in EDITABLE_KEYS and isinstance(v, str)}


def _apply(key: str, value: str) -> None:
    if value:
        os.environ[key] = value
    else:
        os.environ.pop(key, None)


async def load_into_env(db) -> int:
    """Start-up: put the saved settings into os.environ. Returns how many keys."""
    n = 0
    for k, v in _stored(await _row(db)).items():
        plain = _decrypt(v) if _is_secret(k) else v
        if plain is None:            # encrypted on another server: leave it unset here
            os.environ.pop(k, None)
            continue
        _apply(k, plain)
        n += 1
    return n


async def save(db, changes: dict, username: str) -> list:
    """Save {KEY: value} ('' = clear) to the database and os.environ.
    Returns the keys whose value changed. The caller commits."""
    from models.settings import AppSetting
    bad = [k for k in changes if k not in EDITABLE_KEYS]
    if bad:
        raise ValueError(f"Not editable here: {', '.join(bad)}")
    for k, v in changes.items():
        if any(c in (v or "") for c in "\r\n\x00"):
            raise ValueError(f"{k}: line breaks are not allowed")
    changed = [k for k, v in changes.items() if (os.environ.get(k) or "") != (v or "")]
    row = await _row(db)
    data = _stored(row)
    for k, v in changes.items():
        data[k] = _encrypt(v) if (v and _is_secret(k)) else (v or "")
    payload = json.dumps(data, sort_keys=True)
    if row is None:
        db.add(AppSetting(key=SETTING_KEY, value=payload, updated_by=username,
                          description="Email tab: mailbox settings (passwords encrypted)"))
    else:
        row.value, row.updated_by = payload, username
    for k, v in changes.items():
        _apply(k, v or "")
    return changed
