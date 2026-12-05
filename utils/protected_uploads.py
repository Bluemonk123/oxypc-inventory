"""Uploaded files need a login (2026-11-29, Data Security Checklist A3 / DPDP).

/uploads holds dealer KYC documents (GSTIN, PAN, bank cheque, director
Aadhaar/PAN), payment proofs, GRN papers and ticket files. It used to be a
plain StaticFiles mount: anyone with a link could download a file without
signing in. Now:
  * a logged-in staff user (same checks as every page: active user, token not
    revoked, not idle-expired by the idle middleware) may open any file;
  * a logged-in partner may open only /uploads/partner/photos/ (listing photos
    shown in the partner portal);
  * everyone else gets 401 (page links send them to the login page);
  * files are sent with "Cache-Control: private, no-store" so shared or
    public computers don't keep copies.
"""
from fastapi.staticfiles import StaticFiles
from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse

PARTNER_OK_PREFIX = "/partner/photos/"
INLINE_TYPES = {b"application/pdf", b"image/png", b"image/jpeg", b"image/gif", b"image/webp",
                b"text/plain", b"text/csv"}


async def _staff_ok(request) -> bool:
    if not request.cookies.get("access_token"):
        return False
    from database import AsyncSessionLocal
    from auth.dependencies import get_current_user
    try:
        async with AsyncSessionLocal() as db:
            await get_current_user(request, db)
        return True
    except Exception:
        return False


async def _partner_ok(request) -> bool:
    if not request.cookies.get("partner_token"):
        return False
    from database import AsyncSessionLocal
    from auth.partner_auth import get_current_partner
    try:
        async with AsyncSessionLocal() as db:
            await get_current_partner(request, db)
        return True
    except Exception:
        return False


class ProtectedUploads(StaticFiles):
    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await super().__call__(scope, receive, send)
        request = Request(scope, receive)
        # Starlette versions differ on whether a mounted app sees the full path
        sub = scope.get("path", "")
        sub = sub[len("/uploads"):] if sub.startswith("/uploads/") else sub
        allowed = await _staff_ok(request) or (sub.startswith(PARTNER_OK_PREFIX) and await _partner_ok(request))
        if not allowed:
            accept = request.headers.get("accept", "")
            if "text/html" in accept:
                resp = RedirectResponse("/auth/login", status_code=302)
            else:
                resp = PlainTextResponse("Please sign in to open this file.", status_code=401)
            return await resp(scope, receive, send)

        async def send_private(message):
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"cache-control"]
                headers.append((b"cache-control", b"private, no-store"))
                # Only PDFs and plain images open in the browser; anything else
                # (an old .html / .svg upload, office files) downloads and can't
                # run scripts on our site (Data Security Checklist A6, 2026-12-05).
                ctype = next((v for k, v in headers if k.lower() == b"content-type"), b"").split(b";")[0].strip().lower()
                if ctype not in INLINE_TYPES:
                    headers = [(k, v) for k, v in headers if k.lower() != b"content-disposition"]
                    headers.append((b"content-disposition", b"attachment"))
                    headers.append((b"content-security-policy", b"sandbox; default-src 'none'"))
                message = dict(message, headers=headers)
            await send(message)

        return await super().__call__(scope, receive, send_private)
