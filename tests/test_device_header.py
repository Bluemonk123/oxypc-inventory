"""Device Header "option A" (2026-12-30, Pankaj): Stage badge beside the Tag
Number; make + model and specs; one named box per detail; QC Result is the last
Final QC decision, a green QC Report download when passed; urgent strip below."""
import re
import uuid
from types import SimpleNamespace as NS

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_rental_doc_numbers import _run


def test_head_specs():
    from routers.devices import _head_specs
    blank = dict(cpu=None, generation=None, total_ram_size=None, ram_gb=None, ram_summary=None, total_hdd_size=None,
                 storage_gb=None, hdd_capacity_gb=None, hdd_summary=None, storage_type=None)
    assert _head_specs(NS(**blank)) == []
    assert _head_specs(NS(**{**blank, "cpu": "I7", "generation": "10TH", "ram_gb": 16, "storage_gb": 256,
                             "storage_type": "SSD"})) == ["I7 10TH", "16 GB RAM", "256 GB SSD"]


def test_header_page(app_client, make_user):  # noqa: F811
    tag = f"DH{uuid.uuid4().hex[:8].upper()}"
    # tag, stage, last Final QC decision, latest saved report, QC Result shown
    cases = [("A", "final_qc", "pass", "PASS", "Waiting"), ("B", "ready_to_sale", "pass", "PASS", "QC Report"),
             ("C", "ready_to_sale", "pass", None, "Pass"), ("D", "sold", "pass", "FAIL", "Pass"),
             ("E", "l1", "fail", "PASS", "Fail"), ("F", "stock_in", None, None, "Not done")]
    _run(f"""
from datetime import datetime, timedelta
from models.notes_history import NotesHistory
from models.stress import StressTestResult
lot = (await db.execute(text("select id from lots limit 1"))).scalar()
for x, st, fq, rep, _ in {cases!r}:
    db.add(Device(id=uuid.uuid4(), barcode="{tag}" + x, lot_id=lot, brand="HP", model="EliteBook 840 G7", entity="OxyPC Computers",
                  current_stage=DeviceStage(st), final_qc_status=fq, serial_no="5CG" if x == "A" else "N/A",
                  grn_number="000000000002" if x == "A" else None))
    if rep:
        db.add(StressTestResult(barcode="{tag}" + x, overall_status=rep, run_at=datetime.now()))
await db.flush()
await db.execute(text("update devices set flagged_at = now(), flag_reason = 'Customer order' where barcode = '{tag}A'"))
did = (await db.execute(text("select id from devices where barcode = '{tag}A'"))).scalar()
db.add(NotesHistory(device_id=did, record_type="device", record_id=str(did), note_type="Complaint", category="Battery",
                    note_text="x", written_by="t", written_at=datetime.now() + timedelta(hours=6)))
await db.commit()
""")
    try:
        u, p = make_user("admin")
        _login(app_client, u, p)

        def head(t):
            page = app_client.get(f"/devices/{t}?from=repair_l1").text
            return page.split('<div class="dd-header">')[1].split('<div class="row g-3">')[0]

        def qc(h):
            return " ".join(re.sub(r"<[^>]+>", " ", h.split(">QC Result</div>")[1].split(">Lot</div>")[0].split("<div class=\"dd-k\"")[0]).split())

        h = head(tag + "A")
        order = [h.index(x) for x in (tag + "A", ">Final QC</span>", ">Complaint<", "HP EliteBook 840 G7", "iqcCompareBtn", ">Notes</span>",
                                      ">Entity<", ">Grade<", ">QC Result<", "Open lot", "Open GRN", ">5CG<", "Assign Location", "dd-urgent")]
        assert order == sorted(order), order
        assert "/repair/l1" not in h and h.count("Final QC</span>") == 1
        for x, _st, _fq, _rep, want in cases:
            h = head(tag + x)
            assert qc(h) == want, (x, qc(h))
            assert ("/report?result_id=" in h) == (want == "QC Report")
            if x != "A":
                assert "N/A" not in h and "dd-urgent" not in h
        url = re.search(r'href="(/stress/[^"]+/report\?result_id=\d+)"', head(tag + "B")).group(1)
        r = app_client.get(url)
        assert r.status_code == 200 and r.content[:4] == b"%PDF"
    finally:
        _run(f"""
await db.execute(text("delete from notes_history where device_id in (select id from devices where barcode like '{tag}%')"))
await db.execute(text("delete from stress_test_results where barcode like '{tag}%'"))
for t in ("stage_movements", "device_location_logs"):
    await db.execute(text(f"delete from {{t}} where device_id in (select id from devices where barcode like '{tag}%')"))
await db.execute(text("delete from devices where barcode like '{tag}%'"))
await db.commit()
""")
