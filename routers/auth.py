import secrets
import time
from templates_config import templates
from datetime import datetime, timedelta
from utils.client_ip import client_ip
from utils.timezone import app_now
from fastapi import APIRouter, Depends, Form, Request, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, func
from database import get_db
from models.user import User, LoginLog
from auth.dependencies import (verify_password_async, hash_password_async,
                               create_access_token, get_current_user, verify_csrf)
from config import ACCESS_TOKEN_EXPIRE_MINUTES, COOKIE_SECURE
from limiter import limiter, ip_key_func


# Where a non-admin user starts. My Attendance is first so staff check in
# before anything else; every page they used to land on is still one click
# away in the sidebar. /attendance needs only a valid session — no module
# permission — so no role can be stranded here.
NON_ADMIN_LANDING = "/attendance"


def _first_landing(role_value: str) -> str:
    """Return the page to send a user to immediately after login.

    Admin lands on the Admin Dashboard; every other role lands on My
    Attendance.
    """
    if role_value == "admin":
        return "/dashboard"
    return NON_ADMIN_LANDING

router = APIRouter(prefix="/auth", tags=["auth"])

MAX_FAILED_ATTEMPTS = 5
LOCKOUT_MINUTES = 15


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, error: str = None, db: AsyncSession = Depends(get_db)):
    # Still signed in (2026-12-09, installed phone app): opening the app or the
    # login page with a live session goes straight to the user's home page
    # instead of asking for the password again.
    if not error and request.cookies.get("access_token"):
        try:
            _u = await get_current_user(request, db)
            from services.landing import landing_for
            return RedirectResponse(url=await landing_for(db, getattr(_u.role, "value", None) or str(_u.role)), status_code=302)
        except Exception:
            pass
    # Pre-issue a csrf_token cookie so the login form CSRF check works before session exists.
    # Reuse the browser's existing token (2026-11-15): issuing a new one on every
    # GET meant another tab, or a background request bounced to this page after
    # the session expired, replaced the cookie under an open login form — its
    # first Sign In then failed with no message.
    csrf_tok = request.cookies.get("csrf_token") or secrets.token_hex(32)
    resp = templates.TemplateResponse("login.html", {
        "request": request,
        "error": error,
        "login_csrf": csrf_tok,
    })
    resp.set_cookie("csrf_token", csrf_tok, httponly=False, samesite="strict", secure=COOKIE_SECURE)
    return resp


@router.post("/login")
@limiter.limit("20/minute", key_func=ip_key_func)
async def login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    csrf_token: str = Form(""),
    db: AsyncSession = Depends(get_db),
):
    def _login_error_resp(request, error_msg):
        """Return login page with a fresh CSRF token on error (re-render for retry).
        The username stays filled in (2026-11-15)."""
        tok = secrets.token_hex(32)
        resp = templates.TemplateResponse(
            "login.html", {"request": request, "error": error_msg, "login_csrf": tok,
                           "username": username}
        )
        resp.set_cookie("csrf_token", tok, httponly=False, samesite="strict", secure=COOKIE_SECURE)
        return resp

    # CSRF double-submit check done here, not with verify_csrf (2026-11-15): that
    # dependency answers a mismatch with a bare redirect to this page, so a login
    # form left open (token replaced meanwhile) just reloaded empty with no
    # message. Same check, but the user is told and can sign in straight away.
    cookie_tok = request.cookies.get("csrf_token", "")
    if not cookie_tok or not csrf_token or not secrets.compare_digest(cookie_tok, csrf_token):
        return _login_error_resp(request, "The sign-in page had expired. Please sign in again.")

    result = await db.execute(select(User).where(User.username == username))
    user = result.scalar_one_or_none()

    if user:
        # Lockout: count failed attempts in the last LOCKOUT_MINUTES
        cutoff = app_now() - timedelta(minutes=LOCKOUT_MINUTES)
        fail_r = await db.execute(
            select(func.count(LoginLog.id)).where(
                LoginLog.user_id == user.id,
                LoginLog.action == "login_failed",
                LoginLog.timestamp >= cutoff,
            )
        )
        if (fail_r.scalar() or 0) >= MAX_FAILED_ATTEMPTS:
            from services.security_alerts import account_locked   # E9 (2026-11-29)
            await account_locked(db, user.username, client_ip(request))
            return _login_error_resp(request,
                f"Account locked — too many failed attempts. "
                f"Try again in {LOCKOUT_MINUTES} minutes.")

    if not user or not await verify_password_async(password, user.password_hash):
        # Log the failure against the real account (prevents FK violation; generic message
        # avoids user-enumeration via different error text)
        if user:
            db.add(LoginLog(user_id=user.id, action="login_failed",
                            ip_address=client_ip(request)))
            await db.commit()
            from services.security_alerts import check_failed_login_spike   # E9 (2026-11-29)
            await check_failed_login_spike(db)
        return _login_error_resp(request, "Invalid username or password")
    if not user.status:
        return _login_error_resp(request, "Account is disabled. Contact admin.")

    # 2-Step Login (2026-11-29): roles switched on in Master Data → MFA must
    # also pass an authenticator code — unless this computer is remembered.
    from services import mfa as _mfa
    if await _mfa.requires_mfa(db, user) and not _mfa.is_trusted(request.cookies.get(_mfa.TRUST_COOKIE), user):
        resp = RedirectResponse(url="/auth/mfa" if user.mfa_enabled else "/auth/mfa/setup", status_code=302)
        resp.set_cookie(_mfa.PENDING_COOKIE, _mfa.pending_token(user), httponly=True, samesite="strict",
                        max_age=_mfa.PENDING_MINUTES * 60, secure=COOKIE_SECURE)
        return resp
    return await _start_session(db, request, user)


async def _start_session(db, request, user, note=None, response=None):
    """Issue the login session (cookies + login log) — after the password, or
    after the password AND the 2-step code. `response` lets the MFA setup page
    carry the cookies while it shows the backup codes."""
    token = create_access_token({"sub": user.username, "role": user.role})

    await db.execute(
        update(User).where(User.id == user.id).values(last_login=app_now())
    )
    log = LoginLog(user_id=user.id, action="login", ip_address=client_ip(request), notes=note)
    db.add(log)
    await db.commit()

    csrf_tok = secrets.token_hex(32)
    # Landing page set for the role in Master Data (2026-11-15), else the old rule
    from services.landing import landing_for
    landing = await landing_for(db, getattr(user.role, "value", None) or str(user.role))
    if response is None:
        response = RedirectResponse(url=landing, status_code=302)
    _max_age = ACCESS_TOKEN_EXPIRE_MINUTES * 60
    _expires_epoch = int(time.time()) + _max_age
    # SameSite=Lax for the login cookie (2026-12-09): the installed phone app
    # opens like a link from outside the site, and a Strict cookie is not sent
    # on that first page, so every app launch asked for the password even within
    # the session. Lax still keeps it off cross-site form posts, and every
    # change also needs the CSRF token.
    response.set_cookie("access_token", token, httponly=True, samesite="lax",
                        max_age=_max_age, secure=COOKIE_SECURE)
    response.set_cookie("csrf_token", csrf_tok, httponly=False, samesite="strict",
                        max_age=_max_age, secure=COOKIE_SECURE)
    # session_expires: non-httponly so JS can read it for the warning popup
    response.set_cookie("session_expires", str(_expires_epoch), httponly=False,
                        samesite="strict", max_age=_max_age, secure=COOKIE_SECURE)
    response.delete_cookie("mfa_pending", path="/")
    # Login attendance prompt (2026-12-02): after login every page asks
    # "Submit Your Attendance" (mandatory) until the user checks in, or until
    # 6:00 PM; /attendance/prompt-status decides, logout clears the flag.
    response.set_cookie("att_prompt", "1", httponly=False, samesite="strict",
                        max_age=12 * 3600, secure=COOKIE_SECURE)
    return response


# ── 2-Step Login pages (2026-11-29) ───────────────────────────────────────────
async def _pending_user(request, db):
    from services import mfa as _mfa
    uname = _mfa.read_pending(request.cookies.get(_mfa.PENDING_COOKIE))
    if not uname:
        return None
    u = (await db.execute(select(User).where(User.username == uname))).scalar_one_or_none()
    return u if (u and u.status) else None


def _mfa_page(request, mode, user, error=None, **extra):
    tok = request.cookies.get("csrf_token") or secrets.token_hex(32)
    resp = templates.TemplateResponse("auth_mfa.html", {
        "request": request, "mode": mode, "full_name": user.full_name or user.username,
        "error": error, "csrf": tok, **extra})
    if not request.cookies.get("csrf_token"):
        resp.set_cookie("csrf_token", tok, httponly=False, samesite="strict", secure=COOKIE_SECURE)
    return resp


def _setpw_page(why, request, user, error=None):
    """Set-password page with the right greeting ("new" account / admin "reset")."""
    return _mfa_page(request, "setpw", user, error, pw_reason=why)


def _csrf_ok(request, csrf_token):
    c = request.cookies.get("csrf_token", "")
    return bool(c and csrf_token and secrets.compare_digest(c, csrf_token))


async def _mfa_locked(db, user) -> bool:
    cutoff = app_now() - timedelta(minutes=LOCKOUT_MINUTES)
    n = (await db.execute(select(func.count(LoginLog.id)).where(
        LoginLog.user_id == user.id, LoginLog.action == "mfa_failed", LoginLog.timestamp >= cutoff))).scalar() or 0
    return n >= MAX_FAILED_ATTEMPTS


@router.get("/mfa", response_class=HTMLResponse)
async def mfa_page(request: Request, db: AsyncSession = Depends(get_db)):
    user = await _pending_user(request, db)
    if user is None:
        return RedirectResponse(url="/auth/login", status_code=302)
    if not user.mfa_enabled:
        return RedirectResponse(url="/auth/mfa/setup", status_code=302)
    return _mfa_page(request, "verify", user)


@router.post("/mfa")
@limiter.limit("10/minute", key_func=ip_key_func)
async def mfa_verify(request: Request, code: str = Form(""), remember: str = Form(""),
                     csrf_token: str = Form(""), db: AsyncSession = Depends(get_db)):
    from services import mfa as _mfa
    user = await _pending_user(request, db)
    if user is None:
        return RedirectResponse(url="/auth/login", status_code=302)
    if not user.mfa_enabled:
        return RedirectResponse(url="/auth/mfa/setup", status_code=302)
    if not _csrf_ok(request, csrf_token):
        return _mfa_page(request, "verify", user, "The page had expired — enter the code again.")
    if await _mfa_locked(db, user):
        return _mfa_page(request, "verify", user,
                         f"Too many wrong codes — try again in {LOCKOUT_MINUTES} minutes.")
    raw = _mfa.decrypt_secret(user.mfa_secret)
    note = None
    if raw and _mfa.verify_totp(raw, code):
        note = "2-step: app code"
    elif _mfa.use_backup_code(user, code):
        note = f"2-step: backup code ({_mfa.backup_codes_left(user)} left)"
    if note is None:
        db.add(LoginLog(user_id=user.id, action="mfa_failed", ip_address=client_ip(request)))
        await db.commit()
        from services.security_alerts import check_failed_login_spike   # E9
        await check_failed_login_spike(db)
        return _mfa_page(request, "verify", user, "That code is not right. Check the time on your phone and try again.")
    resp = await _start_session(db, request, user, note=note)
    if remember:
        resp.set_cookie(_mfa.TRUST_COOKIE, _mfa.trust_token(user), httponly=True, samesite="strict",
                        max_age=_mfa.TRUST_DAYS * 86400, secure=COOKIE_SECURE)
    return resp


@router.get("/mfa/setup", response_class=HTMLResponse)
async def mfa_setup_page(request: Request, db: AsyncSession = Depends(get_db)):
    from services import mfa as _mfa
    user = await _pending_user(request, db)
    if user is None:
        return RedirectResponse(url="/auth/login", status_code=302)
    if user.mfa_enabled:
        return RedirectResponse(url="/auth/mfa", status_code=302)
    raw = _mfa.decrypt_secret(user.mfa_secret) if user.mfa_secret else None
    if not raw:   # first visit (or a secret from an old SECRET_KEY): new one
        raw = _mfa.new_secret()
        user.mfa_secret = _mfa.encrypt_secret(raw)
        await db.commit()
    return _mfa_page(request, "setup", user, qr_svg=_mfa.qr_svg(_mfa.provisioning_uri(raw, user.username)),
                     manual_key=" ".join(raw[i:i + 4] for i in range(0, len(raw), 4)))


@router.post("/mfa/setup")
@limiter.limit("10/minute", key_func=ip_key_func)
async def mfa_setup_confirm(request: Request, code: str = Form(""), csrf_token: str = Form(""),
                            db: AsyncSession = Depends(get_db)):
    from services import mfa as _mfa
    from services.audit_engine import audit
    user = await _pending_user(request, db)
    if user is None:
        return RedirectResponse(url="/auth/login", status_code=302)
    if user.mfa_enabled:
        return RedirectResponse(url="/auth/mfa", status_code=302)
    raw = _mfa.decrypt_secret(user.mfa_secret)
    if not _csrf_ok(request, csrf_token) or not raw or not _mfa.verify_totp(raw, code):
        if raw:
            return _mfa_page(request, "setup", user, "That code is not right — scan the QR again and enter the new code.",
                             qr_svg=_mfa.qr_svg(_mfa.provisioning_uri(raw, user.username)),
                             manual_key=" ".join(raw[i:i + 4] for i in range(0, len(raw), 4)))
        return RedirectResponse(url="/auth/mfa/setup", status_code=302)
    plain, hashes = _mfa.new_backup_codes()
    user.mfa_enabled, user.mfa_backup_codes = True, hashes
    await audit(db, user=user, action="MFA_SETUP", table_name="users", record_id=str(user.id),
                new_value={"username": user.username}, request=request)
    from services.landing import landing_for
    landing = await landing_for(db, getattr(user.role, "value", None) or str(user.role))
    page = _mfa_page(request, "codes", user, backup_codes=plain, next_url=landing)
    page.headers["Cache-Control"] = "no-store"
    return await _start_session(db, request, user, note="2-step: setup", response=page)


@router.post("/logout")
async def logout(request: Request, db: AsyncSession = Depends(get_db)):
    """Always log the user out.

    Deliberately NOT behind verify_csrf. When the CSRF cookie was missing or
    stale the dependency bounced the request before this body ran, so the
    session cookie was never cleared — the user landed on the login page still
    authenticated, looking logged out while they were not. A logout that can
    fail is worse than the risk it guards against, and the auth cookies are
    SameSite=strict, so a cross-site POST cannot carry them here anyway.

    303 See Other, not 302/307: the browser must switch to GET for the login
    page. A method-preserving redirect turns this into POST /auth/login, which
    rejects it and redirects again — the ERR_TOO_MANY_REDIRECTS loop.
    """
    # End this session server-side too (Data Security Checklist E3, 2026-11-29):
    # remember the token id until its expiry, so a copied cookie stops working.
    # Never blocks the logout itself.
    try:
        import time as _t
        from jose import jwt as _jwt
        from config import SECRET_KEY as _SK
        from auth.dependencies import ALGORITHM as _ALG, REVOKED_PREFIX
        from models.settings import AppSetting
        from sqlalchemy import delete as _delete
        _tok = request.cookies.get("access_token")
        if _tok:
            _p = _jwt.decode(_tok, _SK, algorithms=[_ALG])
            if _p.get("jti"):
                _key = REVOKED_PREFIX + str(_p["jti"])[:40]
                if await db.get(AppSetting, _key) is None:
                    db.add(AppSetting(key=_key, value=str(int(_p.get("exp") or 0)),
                                      description="Logged-out session", updated_by=_p.get("sub")))
                # tidy: drop entries whose token has expired anyway
                await db.execute(_delete(AppSetting).where(
                    AppSetting.key.like(REVOKED_PREFIX + "%"),
                    AppSetting.value < str(int(_t.time()))))
                await db.commit()
    except Exception:
        await db.rollback()
    response = RedirectResponse(url="/auth/login", status_code=303)
    response.delete_cookie("att_prompt", path="/")   # login attendance prompt flag
    # session_expires was previously left behind: a stale expiry cookie makes
    # the session watcher on the next page think the session already died.
    for name in ("access_token", "csrf_token", "session_expires"):
        response.delete_cookie(name, path="/")
    return response


@router.get("/profile", response_class=HTMLResponse)
async def profile_page(request: Request, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return templates.TemplateResponse("profile.html", {"request": request, "current_user": current_user})


@router.post("/profile", response_class=HTMLResponse)
async def profile_update(
    request: Request,
    full_name: str = Form(...),
    whatsapp_number: str = Form(""),
    email: str = Form(""),
    _csrf=Depends(verify_csrf),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await db.execute(
        update(User).where(User.id == current_user.id).values(
            full_name=full_name.strip(),
            whatsapp_number=whatsapp_number.strip() or None,
            email=email.strip() or None,
        )
    )
    await db.commit()
    return RedirectResponse(url="/auth/profile?success=Profile+updated", status_code=302)


@router.post("/change-password", response_class=HTMLResponse)
async def change_password(
    request: Request,
    current_password: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
    _csrf=Depends(verify_csrf),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if not await verify_password_async(current_password, current_user.password_hash):
        return templates.TemplateResponse("profile.html", {
            "request": request, "current_user": current_user,
            "pw_error": "Current password is incorrect",
        })
    if new_password != confirm_password:
        return templates.TemplateResponse("profile.html", {
            "request": request, "current_user": current_user,
            "pw_error": "New passwords do not match",
        })
    from utils.password_policy import password_problem   # Data Security Checklist E4 (2026-11-29)
    _bad = password_problem(new_password, current_user.username)
    if _bad:
        return templates.TemplateResponse("profile.html", {
            "request": request, "current_user": current_user, "pw_error": _bad,
        })
    await db.execute(
        update(User).where(User.id == current_user.id).values(
            password_hash=await hash_password_async(new_password)
        )
    )
    await db.commit()
    return RedirectResponse(url="/auth/profile?success=Password+changed+successfully", status_code=302)


# ── Set own password after an admin reset (D2, 2026-11-29) ───────────────────
# No "current password" asked: the user has just signed in with the password
# the admin gave them. services/password_reset.py holds the flag.
@router.get("/set-password", response_class=HTMLResponse)
async def set_password_page(request: Request, current_user: User = Depends(get_current_user),
                            db: AsyncSession = Depends(get_db)):
    from services import password_reset as _pwr
    why = await _pwr.reason(db, current_user.id)
    if not why:
        return RedirectResponse(url="/dashboard", status_code=302)
    return _mfa_page(request, "setpw", current_user, pw_reason=why)


@router.post("/set-password")
async def set_password_save(request: Request, new_password: str = Form(""), confirm_password: str = Form(""),
                            csrf_token: str = Form(""), current_user: User = Depends(get_current_user),
                            db: AsyncSession = Depends(get_db)):
    from services import password_reset as _pwr
    from utils.password_policy import password_problem
    why = await _pwr.reason(db, current_user.id)
    if not why:
        return RedirectResponse(url="/dashboard", status_code=302)
    if not _csrf_ok(request, csrf_token):
        return _setpw_page(why, request, current_user, "Your session form expired. Please try again.")
    if new_password != confirm_password:
        return _setpw_page(why, request, current_user, "The two passwords do not match.")
    bad = password_problem(new_password, current_user.username)
    if bad:
        return _setpw_page(why, request, current_user, bad)
    if await verify_password_async(new_password, current_user.password_hash):
        return _setpw_page(why, request, current_user,
                         "Choose a different password from the one the admin gave you.")
    await db.execute(update(User).where(User.id == current_user.id).values(
        password_hash=await hash_password_async(new_password)))
    await _pwr.clear(db, current_user.id)
    db.add(LoginLog(user_id=current_user.id, action="password_set", ip_address=client_ip(request),
                    notes="Own password set at first login" if why == "new" else "Own password set after admin reset"))
    await db.commit()
    from services.landing import landing_for
    landing = await landing_for(db, getattr(current_user.role, "value", None) or str(current_user.role))
    return RedirectResponse(url=landing, status_code=302)


@router.get("/extend-session")
async def extend_session(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """
    Re-issues JWT and session_expires cookies without a page reload.
    Called by the session warning popup's 'Stay Logged In' button via fetch().
    Returns JSON {ok: true} on success, 401 if the current token is expired/invalid.
    """
    from fastapi.responses import JSONResponse
    try:
        current_user = await get_current_user(request, db)
    except Exception:
        return JSONResponse({"ok": False, "reason": "session_expired"}, status_code=401)

    token = create_access_token({"sub": current_user.username, "role": current_user.role})
    csrf_tok = secrets.token_hex(32)
    _max_age = ACCESS_TOKEN_EXPIRE_MINUTES * 60
    _expires_epoch = int(time.time()) + _max_age

    response = JSONResponse({"ok": True})
    response.set_cookie("access_token", token, httponly=True, samesite="lax", max_age=_max_age, secure=COOKIE_SECURE)
    response.set_cookie("csrf_token", csrf_tok, httponly=False, samesite="strict", max_age=_max_age, secure=COOKIE_SECURE)
    response.set_cookie("session_expires", str(_expires_epoch), httponly=False,
                        samesite="strict", max_age=_max_age, secure=COOKIE_SECURE)
    return response
