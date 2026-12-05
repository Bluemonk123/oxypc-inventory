"""Browser security policy (Data Security Checklist C9, 2026-12-05).

- script-src is enforced without 'unsafe-inline', with a fresh nonce per request;
  the nonce on the page's inline <script> tags matches the header.
- No template has an inline on*="" handler or a javascript: URL, and every
  inline <script> carries nonce="{{ csp_nonce() }}" (a new one would be blocked
  by the browser, so this test fails first).
- Every data-on-* builtin used in templates exists in static/js/csp-actions.js.
"""
import glob
import pathlib
import re

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)

ROOT = pathlib.Path(__file__).resolve().parent.parent
EV = (r"(click|change|input|submit|keyup|keydown|blur|focus|load|error|mouseover|mouseout|mouseenter|"
      r"mouseleave|dblclick|paste|keypress|reset|search|contextmenu|drag\w*|drop|touch\w*|pointer\w*)")


def _templates():
    for f in glob.glob(str(ROOT / "templates" / "**" / "*.html"), recursive=True):
        yield f.split("templates")[-1], open(f, encoding="utf-8").read()


def test_no_inline_handlers_and_all_scripts_have_nonce():
    bad = []
    for rel, s in _templates():
        s_nc = re.sub(r"\{#.*?#\}", "", s, flags=re.S)
        for m in re.finditer(r"(?<![\w-])on" + EV + r"\s*=\s*\\?[\"']", s_nc):
            bad.append(f"handler {rel}: {s_nc[m.start():m.start() + 60]!r}")
        if re.search(r"javascript:", s_nc, re.I):
            bad.append(f"javascript: URL {rel}")
        for m in re.finditer(r"<script\b([^>]*)>", s_nc, re.I):
            a = m.group(1)
            if "src=" not in a and "nonce=" not in a and not re.search(r"type=[\"']?application/(ld\+)?json", a):
                bad.append(f"no nonce {rel}")
    assert not bad, "\n".join(bad[:30])


def test_builtins_used_exist():
    js = (ROOT / "static" / "js" / "csp-actions.js").read_text(encoding="utf-8")
    have = set(re.findall(r"'(@[a-z-]+)'\s*:", js))
    used = set()
    for _, s in _templates():
        used |= set(re.findall(r'data-on-[a-z]+="(@[a-z-]+)"', s))
    assert used <= have, used - have


def test_header_nonce_matches_page(app_client, make_user):  # noqa: F811
    u, p = make_user("admin")
    _login(app_client, u, p)
    r = app_client.get("/dashboard")
    csp = r.headers["content-security-policy"]
    assert "'unsafe-inline'" not in csp and "script-src 'self' 'nonce-" in csp
    nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
    page_nonces = set(re.findall(r'<script nonce="([^"]+)"', r.text))
    assert page_nonces == {nonce}, (nonce, page_nonces)
    r2 = app_client.get("/dashboard")
    assert re.search(r"'nonce-([^']+)'", r2.headers["content-security-policy"]).group(1) != nonce
