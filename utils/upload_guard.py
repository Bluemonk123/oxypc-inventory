"""Upload guard for every route (Data Security Checklist A6, 2026-12-05).

Only some upload routes checked size and file type themselves (utils/uploads.py
read_upload). This ASGI middleware puts one floor under ALL of them, so a new
route can't ship without it:

* multipart/form-data requests larger than OXYPC_MAX_UPLOAD_MB (default 25 MB)
  are refused before the route runs;
* every attached file must have one of the allowed extensions (documents,
  images, spreadsheets, CSV, ZIP). HTML, SVG, scripts, programs etc. are
  refused, so nothing uploaded can open as a live page on our site.

Routes keep their own stricter checks (KYC 10 MB, logo 2 MB, ...).

A refused HTML form goes back to the page it came from with ?error=<message>
(base.html shows it); a fetch/AJAX call gets JSON {"ok": false, "error": ...}.
"""
import json
import os
import re
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

MB = 1024 * 1024
MAX_BYTES = int(float(os.environ.get("OXYPC_MAX_UPLOAD_MB") or 25) * MB)

ALLOWED_EXTS = frozenset({
    ".pdf", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif",
    ".csv", ".txt", ".xls", ".xlsx", ".xlsm",
    ".doc", ".docx", ".ppt", ".pptx", ".zip",
})
# A path prefix that may take an extra type, because the route itself
# sanitises it (QA workflow diagrams: SVG is checked for scripts in routers/qa_uat.py).
EXTRA_EXTS = {"/qa/workflow/": frozenset({".svg"})}

_FILENAME = re.compile(rb'content-disposition:[^\r\n]*?\bfilename\*?=(?:"([^"\r\n]*)"|([^;\r\n]*))', re.I)


def _part_headers(body: bytes, content_type: str):
    """Yield only the header block of each multipart part (never file bytes)."""
    m = re.search(r'boundary="?([^";]+)"?', content_type or "", re.I)
    if not m:
        yield body[:8192]
        return
    sep = b"--" + m.group(1).encode("latin-1")
    for part in body.split(sep)[1:]:
        head = part.split(b"\r\n\r\n", 1)[0]
        yield head[:4096]


def _filenames(body: bytes, content_type: str = ""):
    for head in _part_headers(body, content_type):
        m = _FILENAME.search(head)
        if not m:
            continue
        raw = (m.group(1) if m.group(1) is not None else m.group(2) or b"").strip()
        name = raw.decode("utf-8", "replace")
        if name.lower().startswith("utf-8''"):          # RFC 5987 filename*=
            from urllib.parse import unquote
            name = unquote(name[7:])
        yield name.replace("\\", "/").rsplit("/", 1)[-1]


def problem(path: str, body: bytes, content_type: str = ""):
    """Return a plain message if the upload must be refused, else None."""
    allowed = ALLOWED_EXTS
    for prefix, extra in EXTRA_EXTS.items():
        if path.startswith(prefix):
            allowed = allowed | extra
    for name in _filenames(body, content_type):
        if not name:                      # file input left empty
            continue
        ext = os.path.splitext(name)[1].lower()
        if ext not in allowed:
            return (f"'{name}' can't be uploaded — allowed file types: "
                    + ", ".join(sorted(e.lstrip('.').upper() for e in allowed)) + ".")
    return None


def too_big_message():
    return f"File too large — the limit is {MAX_BYTES // MB} MB per upload."


def _wants_json(headers: dict) -> bool:
    accept = headers.get("accept", "")
    if "application/json" in accept and "text/html" not in accept:
        return True
    if headers.get("x-requested-with", "").lower() == "xmlhttprequest":
        return True
    if headers.get("x-csrf-token"):                      # our fetch() helpers send this
        return True
    mode = headers.get("sec-fetch-mode", "")
    return bool(mode) and mode != "navigate"


def _back_url(headers: dict, host: str, msg: str) -> str:
    ref = headers.get("referer", "")
    parts = urlsplit(ref)
    if not ref or (parts.netloc and parts.netloc != host):
        return "/?" + urlencode({"error": msg})
    q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in ("error", "success", "msg")]
    q.append(("error", msg))
    return urlunsplit(("", "", parts.path or "/", urlencode(q), ""))


async def _refuse(send, headers: dict, msg: str, status: int):
    if _wants_json(headers):
        body = json.dumps({"ok": False, "error": msg, "detail": msg}).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    else:
        body = b""
        loc = _back_url(headers, headers.get("host", ""), msg)
        await send({"type": "http.response.start", "status": 303,
                    "headers": [(b"location", loc.encode("latin-1", "replace")), (b"content-length", b"0")]})
    await send({"type": "http.response.body", "body": body})


class UploadGuard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") not in ("POST", "PUT", "PATCH"):
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        if not headers.get("content-type", "").lower().startswith("multipart/form-data"):
            return await self.app(scope, receive, send)
        try:
            declared = int(headers.get("content-length") or 0)
        except ValueError:
            declared = 0
        if declared > MAX_BYTES:
            return await _refuse(send, headers, too_big_message(), 413)

        chunks, total, more = [], 0, True
        while more:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            chunk = msg.get("body", b"")
            total += len(chunk)
            if total > MAX_BYTES:
                return await _refuse(send, headers, too_big_message(), 413)
            chunks.append(chunk)
            more = msg.get("more_body", False)
        body = b"".join(chunks)

        why = problem(scope.get("path", ""), body, headers.get("content-type", ""))
        if why:
            return await _refuse(send, headers, why, 400)

        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        return await self.app(scope, replay, send)
