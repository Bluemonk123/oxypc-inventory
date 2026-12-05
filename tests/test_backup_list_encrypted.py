"""Admin backup page lists the nightly job's encrypted backups (.sql.gz.enc) too
(Data Security Checklist E7, 2026-12-05) — encryption must not hide them."""
import asyncio
import json
import os
import time

import pytest
from fastapi import HTTPException

import routers.admin as admin


def _make(tmp_path, name, age_s):
    p = tmp_path / name
    p.write_bytes(b"x" * 10)
    t = time.time() - age_s
    os.utime(p, (t, t))
    return p


def test_list_includes_encrypted_and_plain_newest_first(tmp_path, monkeypatch):
    monkeypatch.setattr(admin, "_BACKUP_DIR", tmp_path)
    _make(tmp_path, "oxypc_20261204_230000.sql.gz", 7200)
    _make(tmp_path, "oxypc_20261205_230000.sql.gz.enc", 60)
    _make(tmp_path, "notes.txt", 10)
    _make(tmp_path, "oxypc_bad.sql.gz.enc", 10)

    assert [f.name for f in admin._backup_files()] == [
        "oxypc_20261205_230000.sql.gz.enc", "oxypc_20261204_230000.sql.gz"]

    body = json.loads(asyncio.run(admin.backup_list(current_user=None)).body)
    assert [(b["filename"], b["encrypted"]) for b in body["backups"]] == [
        ("oxypc_20261205_230000.sql.gz.enc", True),
        ("oxypc_20261204_230000.sql.gz", False)]

    status = json.loads(asyncio.run(admin.backup_status(current_user=None)).body)
    assert status["last_backup"]["filename"] == "oxypc_20261205_230000.sql.gz.enc"
    assert status["total_backups"] == 2


def test_download_name_guard_allows_enc_and_blocks_traversal(tmp_path, monkeypatch):
    monkeypatch.setattr(admin, "_BACKUP_DIR", tmp_path)
    _make(tmp_path, "oxypc_20261205_230000.sql.gz.enc", 60)
    assert admin._safe_backup_path("oxypc_20261205_230000.sql.gz.enc").name.endswith(".enc")
    for bad in ("../.env", "oxypc_20261205_230000.sql.gz.enc.sh", "oxypc_20261205_230000.sql"):
        with pytest.raises(HTTPException):
            admin._safe_backup_path(bad)
