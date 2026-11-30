"""Staff password rule (Data Security Checklist E4, 2026-11-29).

Kept simple on purpose (many staff are not tech-friendly): at least 8
characters with at least one letter and one number, not the username, and
not one of the most-guessed passwords. Applied whenever a password is SET
(new user, admin reset, profile change) — existing passwords keep working.
"""
import re

MIN_LEN = 8
_COMMON = {
    "password", "password1", "password123", "12345678", "123456789", "1234567890", "qwerty123",
    "admin123", "admin@123", "welcome1", "welcome123", "oxypc123", "oxypc@123", "abc12345",
    "india123", "test1234", "11111111", "00000000", "pass1234", "p@ssw0rd",
}
RULE_TEXT = "At least 8 characters, with letters and numbers"


def password_problem(password: str, username: str = "") -> str | None:
    """None when the password is acceptable, else a short message."""
    p = password or ""
    if len(p) < MIN_LEN:
        return f"Password must be at least {MIN_LEN} characters."
    if not re.search(r"[A-Za-z]", p) or not re.search(r"\d", p):
        return "Password must contain both letters and numbers."
    if username and p.lower() == username.strip().lower():
        return "Password can't be the same as the username."
    if p.lower() in _COMMON:
        return "That password is too common — choose another."
    return None
