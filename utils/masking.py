"""Masking of identity numbers on screen (2026-11-29, DPDP / UIDAI rules).

An Aadhaar number (12 digits, spaces or hyphens allowed) is shown only as
XXXX-XXXX-1234. Anything else (PAN, GSTIN…) is returned unchanged.
"""
import re

_AADHAAR = re.compile(r"^\d{12}$")
MASK_MARK = "XXXX-XXXX-"


def mask_aadhaar(value) -> str:
    v = (value or "").strip()
    digits = re.sub(r"[\s-]", "", v)
    if _AADHAAR.match(digits):
        return MASK_MARK + digits[-4:]
    return v


def is_masked(value) -> bool:
    """True for a value that is still the masked display (the user didn't retype it)."""
    return (value or "").strip().upper().startswith(MASK_MARK)
