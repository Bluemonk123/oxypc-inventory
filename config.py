import configparser
import os
import secrets

# Load .env file if present (secrets management — never commit .env)
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
except ImportError:
    pass  # python-dotenv not installed; rely on OS env vars

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "config.ini")
UPLOADS_DIR = os.path.join(BASE_DIR, "uploads")  # for file attachments

_cfg = configparser.ConfigParser()

if os.path.exists(CONFIG_FILE):
    _cfg.read(CONFIG_FILE)

def _get(section, key, default):
    try:
        return _cfg[section][key]
    except KeyError:
        return default

# ── Secrets (Data Security Checklist A10 / C5) ──────────────────────────────
# Real values come from env (.env) or config.ini only. No secret is written in
# this file any more (2026-12-06): the built-in dev database password and OxyQC
# key were removed once production's health page showed no security warnings.
# A missing setting is listed in SECURITY_WARNINGS (logged at startup, shown
# on /admin/system/health); a missing database URL stops the app with a clear
# message, since nothing can work without it.
SECURITY_WARNINGS: list[str] = []
DATABASE_URL = os.environ.get("OXYPC_DATABASE_URL") or _get("database", "url", "")
if not DATABASE_URL:
    raise RuntimeError(
        "No database address: set OXYPC_DATABASE_URL in .env (or [database] url in config.ini), e.g. "
        "OXYPC_DATABASE_URL=postgresql+asyncpg://<user>:<password>@localhost:5432/oxypc_db")
SECRET_KEY = os.environ.get("OXYPC_SECRET_KEY") or _get("security", "secret_key", "")
if not SECRET_KEY:
    SECRET_KEY = secrets.token_hex(32)
    SECURITY_WARNINGS.append("No OXYPC_SECRET_KEY / config.ini secret_key — a random key is used, so every restart logs everyone out.")
# Login session length: 1 day (1440 minutes) on every install - production and
# staging alike (2026-10-17, by request). Fixed here on purpose: production's own
# OXYPC_TOKEN_EXPIRE_MINUTES / config.ini value (8 hours) is no longer read, so
# the length can't drift between machines. Change this one number to change it.
ACCESS_TOKEN_EXPIRE_MINUTES = 1440
REFRESH_TOKEN_EXPIRE_DAYS = int(os.environ.get("OXYPC_REFRESH_DAYS") or _get("security", "refresh_token_expire_days", "7"))
APP_PORT = int(os.environ.get("OXYPC_PORT") or _get("app", "port", "8000"))
APP_HOST = os.environ.get("OXYPC_HOST") or _get("app", "host", "0.0.0.0")
APP_NAME = "OxyPC Inventory Lifecycle"

# Cookie Secure flag — set OXYPC_COOKIE_SECURE=1 in production (HTTPS) so auth
# cookies are never sent over plain HTTP. Defaults off for local LAN/HTTP testing.
COOKIE_SECURE = (os.environ.get("OXYPC_COOKIE_SECURE")
                 or _get("security", "cookie_secure", "0")).strip().lower() in ("1", "true", "yes")

# OxyQC machine-to-machine API key (used by standalone OxyQC app). Not set =
# a random key nobody knows, so OxyQC uploads are refused until it is set
# (2026-12-06: the built-in default key was removed).
OXYQC_API_KEY = os.environ.get("OXYPC_API_KEY") or _get("oxyqc", "api_key", "")
if not OXYQC_API_KEY or OXYQC_API_KEY == "oxyqc-default-key-change-me":
    OXYQC_API_KEY = secrets.token_urlsafe(32)
    SECURITY_WARNINGS.append("No OXYPC_API_KEY — OxyQC uploads are refused until it is set (same key in the OxyQC app).")

# WhatsApp service → app shared secret (header X-WA-Secret). Not set = a random
# value nobody knows, so the wa-service is refused (2026-12-06: the old
# built-in value was removed).
# WhatsApp features are OFF (2026-11-29, Pankaj: not used any more). The
# WhatsApp router and its nav entries were already disabled; this switch also
# stops Care offer sends. OXYPC_WHATSAPP_ENABLED=1 turns the sends back on.
WHATSAPP_ENABLED = (os.environ.get("OXYPC_WHATSAPP_ENABLED") or "0").strip().lower() in ("1", "true", "yes")
WA_SECRET = os.environ.get("OXYPC_WA_SECRET") or _get("whatsapp", "secret", "")
if not WA_SECRET or WA_SECRET == "oxypc-wa-internal":
    WA_SECRET = secrets.token_urlsafe(32)
    if WHATSAPP_ENABLED:
        SECURITY_WARNINGS.append("No OXYPC_WA_SECRET — set it for the app and the wa-service.")

# Ecosystem CORS — comma-separated origins allowed to call /api/v1/*
# Example env: OXYPC_ALLOWED_ORIGINS=https://portal.oxypc.in,https://esg.oxypc.in
ALLOWED_ORIGINS: list[str] = [
    o.strip()
    for o in os.getenv(
        "OXYPC_ALLOWED_ORIGINS",
        "http://localhost:3000,http://localhost:8080,http://localhost:5173",
    ).split(",")
    if o.strip()
]

# Staging banner (2026-11-30). Set OXYPC_STAGING=1 on the staging server
# (app.oxypc.org / 10.199.206.109) so every page says it is not the main server.
STAGING = (os.environ.get("OXYPC_STAGING") or "0").strip().lower() in ("1", "true", "yes")
MAIN_SERVER_URL = (os.environ.get("OXYPC_MAIN_URL") or "https://app.oxypc.com").strip()


def write_default_config():
    cfg = configparser.ConfigParser()
    cfg["database"] = {"url": DATABASE_URL.replace("%", "%%")}
    cfg["security"] = {
        "secret_key": SECRET_KEY,
        "access_token_expire_minutes": str(ACCESS_TOKEN_EXPIRE_MINUTES),
        "refresh_token_expire_days": str(REFRESH_TOKEN_EXPIRE_DAYS),
    }
    cfg["app"] = {"port": str(APP_PORT), "host": APP_HOST}
    cfg["oxyqc"] = {"api_key": OXYQC_API_KEY}
    with open(CONFIG_FILE, "w") as f:
        cfg.write(f)
