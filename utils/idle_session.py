"""Idle logout (2026-11-29, Data Security Checklist E3 / A11).

A login ends after IDLE_MINUTES (default 12 hours since 2026-12-07, Pankaj — was 30 min; OXYPC_IDLE_MINUTES)
with no activity. The next page or action after that goes to the login page
("Signed out after 12 hours with no activity").

How it works — no database writes, works with several app workers:
  * cookie "last_active" = "<epoch>.<signature>", signed with SECRET_KEY and
    tied to the login token's id (jti), so it can't be forged or reused with
    another login;
  * it is refreshed (at most once a minute) on every page load or save;
    background polling (notification bell, server status) does NOT count as
    activity, so an open, untouched tab still times out;
  * no valid cookie -> the login time counts as the last activity.
"""
import hashlib
import hmac
import os
import time
from urllib.parse import quote_plus

from fastapi.responses import JSONResponse, RedirectResponse

IDLE_MINUTES = int(os.environ.get("OXYPC_IDLE_MINUTES") or 720)   # 12 hours (2026-12-07, Pankaj: 30 min signed users out too often; checklist A11 target was 30)
COOKIE = "last_active"
_REFRESH_SECS = 60

# Background requests that are not the user doing something.
_NOT_ACTIVITY = ("/health", "/notifications/unread-count", "/notifications/since")
# Pages that must work without a live login.
_SKIP = ("/static/", "/auth/login", "/auth/logout", "/auth/mfa", "/partner", "/iqc/api", "/api/v1")

EXPIRED_MSG = "Signed out after {} with no activity. Please sign in again."


def _idle_label():
    h, m = divmod(IDLE_MINUTES, 60)
    if m == 0:
        return f"{h} hour" + ("s" if h != 1 else "")
    return f"{IDLE_MINUTES} minutes"


def _sig(jti: str, ts: int) -> str:
    from config import SECRET_KEY
    return hmac.new(SECRET_KEY.encode(), f"{jti}|{ts}".encode(), hashlib.sha256).hexdigest()[:24]


def stamp(jti: str, ts: int = None) -> str:
    ts = int(ts if ts is not None else time.time())
    return f"{ts}.{_sig(jti, ts)}"


def read_stamp(value, jti) -> int | None:
    try:
        ts_s, sig = (value or "").split(".", 1)
        ts = int(ts_s)
    except ValueError:
        return None
    return ts if hmac.compare_digest(sig, _sig(jti, ts)) else None


def set_cookie(response, jti, ts=None):
    from config import ACCESS_TOKEN_EXPIRE_MINUTES, COOKIE_SECURE
    response.set_cookie(COOKIE, stamp(jti, ts), httponly=True, samesite="strict",
                        max_age=ACCESS_TOKEN_EXPIRE_MINUTES * 60, secure=COOKIE_SECURE)


def _claims(token):
    try:
        from jose import jwt
        return jwt.get_unverified_claims(token)
    except Exception:
        return None


async def idle_middleware(request, call_next):
    token = request.cookies.get("access_token")
    path = request.url.path
    if IDLE_MINUTES <= 0 or not token or path.startswith(_SKIP):
        return await call_next(request)
    claims = _claims(token)
    jti = (claims or {}).get("jti")
    if not jti:                      # not our token / issued before ids existed
        return await call_next(request)
    from config import ACCESS_TOKEN_EXPIRE_MINUTES
    now = int(time.time())
    last = read_stamp(request.cookies.get(COOKIE), jti)
    had_stamp = last is not None
    if last is None:                 # no activity recorded -> login time
        try:
            last = int(claims.get("exp")) - ACCESS_TOKEN_EXPIRE_MINUTES * 60
        except (TypeError, ValueError):
            last = now
    if now - last > IDLE_MINUTES * 60:
        msg = EXPIRED_MSG.format(_idle_label())
        from auth.action_guard import _wants_json
        if _wants_json(request):
            resp = JSONResponse({"ok": False, "error": msg, "reason": "session_expired"}, status_code=401)
        else:
            resp = RedirectResponse("/auth/login?error=" + quote_plus(msg), status_code=302)
        for c in ("access_token", COOKIE, "session_expires"):
            resp.delete_cookie(c, path="/")
        return resp
    response = await call_next(request)
    activity = path not in _NOT_ACTIVITY
    if activity and (not had_stamp or now - last >= _REFRESH_SECS):
        set_cookie(response, jti, now)
    return response
