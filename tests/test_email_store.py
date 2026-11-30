"""Email settings in the database (2026-11-30): survive a container rebuild,
secrets encrypted per server, staging never sends."""
import asyncio
import os
import sys
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from services import email_store, email_notify as en


def test_encrypt_roundtrip_and_other_server_cannot_read(monkeypatch):
    enc = email_store._encrypt("p@ss word")
    assert enc.startswith("enc:") and "p@ss" not in enc
    assert email_store._decrypt(enc) == "p@ss word"
    monkeypatch.setattr(email_store, "SECRET_KEY", "another-server-key")
    assert email_store._decrypt(enc) is None          # a copied database cannot use it


def test_load_into_env_skips_foreign_secret(monkeypatch):
    import json, types
    good = email_store._encrypt("pw1")
    monkeypatch.setattr(email_store, "SECRET_KEY", "other")
    foreign = email_store._encrypt("pw2")
    monkeypatch.setattr(email_store, "SECRET_KEY", "other-again")
    row = types.SimpleNamespace(value=json.dumps({"OXYPC_SMTP_HOST": "mail.x", "OXYPC_SMTP_PASSWORD": foreign,
                                                  "NOT_ALLOWED": "x"}))

    async def fake_row(db):
        return row
    monkeypatch.setattr(email_store, "_row", fake_row)
    for k in ("OXYPC_SMTP_HOST", "OXYPC_SMTP_PASSWORD", "NOT_ALLOWED"):
        monkeypatch.delenv(k, raising=False)
    n = asyncio.run(email_store.load_into_env(None))
    assert n == 1 and os.environ["OXYPC_SMTP_HOST"] == "mail.x"
    assert "OXYPC_SMTP_PASSWORD" not in os.environ and "NOT_ALLOWED" not in os.environ
    assert good  # silence unused


def test_staging_never_sends(monkeypatch):
    import config
    monkeypatch.setattr(config, "STAGING", True)
    try:
        asyncio.run(en.send_now(["a@b.com"], "t", "m"))
        raise AssertionError("staging sent an email")
    except RuntimeError as e:
        assert "staging" in str(e).lower()


def test_message_has_date_and_message_id():
    m = en._build({"from": "OxyPC ERP <alerts@ditserv.in>", "reply_to": "", "public_url": ""},
                  ["a@b.com"], [], "T", "m", {})
    assert m["Date"] and m["Message-ID"].endswith("@ditserv.in>")
