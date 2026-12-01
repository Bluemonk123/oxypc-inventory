"""Pre-Sale QC completed before Pass / Fail existed (2026-12-01, Pankaj):
no result was saved, so it is counted and shown as Pass ("pass_old")."""
import asyncio
import types
import uuid


def test_completed_without_result_counts_as_pass():
    from database import AsyncSessionLocal
    from routers.pre_sale_iqc import psiqc_result_map

    async def run():
        async with AsyncSessionLocal() as db:
            did = uuid.uuid4()
            wo = types.SimpleNamespace(status="completed", work_id="PSQC-ZZOLD1")
            pending = types.SimpleNamespace(status="pending", work_id="PSQC-ZZOLD2")
            return await psiqc_result_map(db, {did: wo, uuid.uuid4(): pending}), str(did)
    out, did = asyncio.run(run())
    assert out == {did: "pass_old"}          # pending tags get no result


def test_badges_and_tile_treat_old_as_pass():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    assert 'if _r == "pass_old"' in (root / "routers/sales.py").read_text(encoding="utf-8")
    assert "r.result == 'pass_old'" in (root / "templates/sales_coordinator/index.html").read_text(encoding="utf-8")
    ws = (root / "routers/workid_status.py").read_text(encoding="utf-8")
    assert "counted as Pass (2026-12-01, Pankaj)" in ws
