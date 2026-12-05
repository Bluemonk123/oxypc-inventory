"""Browser security policy with a per-request nonce (Data Security Checklist C9, 2026-12-05).

script-src is ENFORCED without 'unsafe-inline': a script runs only if it comes
from our own /static files or is an inline <script nonce="{{ csp_nonce() }}">
written in our templates. Inline onclick="" handlers are gone (static/js/csp-actions.js
replaces them), so a script injected into a page — e.g. through a saved text
field — is blocked by the browser even if it slipped past escaping.

Other rules (images, frames, connect) stay REPORT-ONLY: the browser only logs
what it would block.

OXYPC_CSP_ENFORCE=0 is an emergency switch: the script rule becomes report-only
again (nothing blocked) without a code change.
"""
import contextvars
import os
import secrets

_nonce = contextvars.ContextVar("csp_nonce", default="")
ENFORCE = os.environ.get("OXYPC_CSP_ENFORCE", "1").strip().lower() not in ("0", "false", "no")


def csp_nonce() -> str:
    """Jinja global: the nonce for this request ('' outside a request)."""
    return _nonce.get()


def policies(nonce: str):
    script = f"script-src 'self' 'nonce-{nonce}'"
    enforced = f"{script}; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"
    report = (f"default-src 'self'; {script}; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
              "font-src 'self' data:; connect-src 'self' http://127.0.0.1:8765; "
              "frame-src 'self' blob: https://www.google.com https://maps.google.com; "
              "frame-ancestors 'self'; object-src 'none'; base-uri 'self'; form-action 'self'")
    if not ENFORCE:
        enforced = "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"
    return enforced, report


class CspNonceMiddleware:
    """Sets a fresh nonce for each request and adds the CSP headers
    (unless the response already carries its own, e.g. sandboxed uploads)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        nonce = secrets.token_urlsafe(18)
        token = _nonce.set(nonce)
        enforced, report = policies(nonce)

        async def _send(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                names = {k.lower() for k, _ in headers}
                if b"content-security-policy" not in names:
                    headers.append((b"content-security-policy", enforced.encode()))
                if b"content-security-policy-report-only" not in names:
                    headers.append((b"content-security-policy-report-only", report.encode()))
                message = dict(message, headers=headers)
            await send(message)

        try:
            return await self.app(scope, receive, _send)
        finally:
            _nonce.reset(token)
