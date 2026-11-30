"""Upload limits (Data Security Checklist A6, 2026-11-29).

read_upload() reads an UploadFile in chunks and stops as soon as it passes
max_bytes, so a huge file never lands in memory; it also checks the file
extension against an allowed list. A rejection raises UploadRejected with a
plain message the route shows to the user.
"""
import os

DOC_EXTS = (".pdf", ".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")
CSV_EXTS = (".csv",)
MB = 1024 * 1024


class UploadRejected(ValueError):
    pass


async def read_upload(upload, *, max_bytes: int, allowed_exts=None, label: str = "File") -> bytes:
    name = (getattr(upload, "filename", "") or "").strip()
    ext = os.path.splitext(name)[1].lower()
    if allowed_exts and ext not in allowed_exts:
        raise UploadRejected(f"{label}: '{name}' is not allowed — use "
                             + ", ".join(e.lstrip('.').upper() for e in allowed_exts) + ".")
    chunks, total = [], 0
    while True:
        chunk = await upload.read(256 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise UploadRejected(f"{label}: '{name}' is larger than {max_bytes // MB} MB.")
        chunks.append(chunk)
    return b"".join(chunks)
