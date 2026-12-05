"""HTTPS hardening (Data Security Checklist A11 / C1 / E1, 2026-12-05).

When a request reached us over HTTPS — directly, or through nginx which says so
in X-Forwarded-Proto — every cookie we set gets the Secure flag and the
response carries Strict-Transport-Security. No server setting is needed, so a
server that has HTTPS is protected even if OXYPC_COOKIE_SECURE / OXYPC_HSTS
were never set. Plain-HTTP LAN access (e.g. http://192.168.x.x:8000) is
unchanged, so nothing breaks there.

OXYPC_HSTS=0 turns the HSTS header off (it is on by default for HTTPS).
"""
import os

_HSTS_OFF = os.environ.get("OXYPC_HSTS", "").strip().lower() in ("0", "false", "no")
HSTS_VALUE = b"max-age=15552000"          # 180 days; no includeSubDomains (other hosts may be HTTP)


def is_https(scope) -> bool:
    if scope.get("scheme") == "https":
        return True
    for k, v in scope.get("headers", []):
        if k == b"x-forwarded-proto":
            return v.split(b",")[0].strip().lower() == b"https"
    return False


def harden_headers(headers):
    out = []
    has_hsts = False
    for k, v in headers:
        lk = k.lower()
        if lk == b"set-cookie" and b"secure" not in [p.strip().lower() for p in v.split(b";")[1:]]:
            v = v + b"; Secure"
        if lk == b"strict-transport-security":
            has_hsts = True
        out.append((k, v))
    if not has_hsts and not _HSTS_OFF:
        out.append((b"strict-transport-security", HSTS_VALUE))
    return out


class HttpsHardening:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not is_https(scope):
            return await self.app(scope, receive, send)

        async def _send(message):
            if message["type"] == "http.response.start":
                message = dict(message)
                message["headers"] = harden_headers(list(message.get("headers", [])))
            await send(message)

        return await self.app(scope, receive, _send)
