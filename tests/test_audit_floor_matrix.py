"""Physical Audits Floor Audit (2026-12-03, Pankaj): below Audit Records, one
matrix of Stage x, per entity, TRC | Showroom | Current | Physical |
Difference for one Report Date. A scan sits under the floor of its
Audit/Physical Location and the Audit/Physical Entity picked in the form.
Scan Done saves a report; Export has Entity, Current Stage and Current
Location on every tag sheet."""
import io

from tests.test_customise_grn import _q
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)

DAY = "2031-01-07"
RID = "11111111-2222-3333-4444-5555555555c1"


def _cleanup(did=None):
    _q(f"delete from audit_record_items where audit_record_id in (select id from audit_records where report_date = '{DAY}')")
    _q(f"delete from audit_records where report_date = '{DAY}'")
    _q("delete from device_location_logs where notes = 'zz floor matrix test'")
    _q(f"delete from app_settings where key = 'audit_scan_done:{DAY}'")


def _row(d, stage_label):
    return next(r for r in d["rows"] if r["stage"] == stage_label)


def test_floor_matrix_entities_scan_done_and_export(app_client, make_user):  # noqa: F811
    show = _q("select id from storage_locations where zone = 'showroom' limit 1")
    trc = _q("select id from storage_locations where zone = 'workshop' limit 1")
    dev = _q("select d.id||'|'||d.barcode||'|'||d.current_stage from devices d join lots l on l.id = d.lot_id "
             "where d.is_trashed is not true and d.is_active is not false and l.is_trashed is not true "
             "and d.entity = 'OxyPC Computers' and d.current_stage not in ('sold','l2','grn') limit 1")
    if not show or show == "None" or not trc or trc == "None" or not dev or dev == "None":
        return
    did, bc, stage = dev.split("|")
    OXY, REN = "OxyPC Computers", "Renew Circuits"
    _cleanup()
    try:
        u, pw = make_user("admin")
        _login(app_client, u, pw)
        csrf = app_client.cookies.get("csrf_token") or "dummy"
        uid = _q(f"select id from users where username = '{u}'")
        _q(f"insert into device_location_logs (id, device_id, location_id, action, actor_id, notes, logged_at) "
           f"values (gen_random_uuid(), '{did}', '{show}', 'moved', '{uid}', 'zz floor matrix test', now() + interval '1 day')")

        from routers.physical_audits import _stage_label, _matrix_key
        from models.device import DeviceStage
        label = _stage_label(_matrix_key(DeviceStage(stage)))

        d = app_client.get("/audits/matrix", params={"report_date": DAY}).json()
        assert d["report_date"] == DAY and d["status"] == "Not Start Yet"
        assert d["entities"] == [OXY, REN]                                # audited entities only
        assert "GRN Receipt" not in [r["stage"] for r in d["rows"]]     # not a floor stage
        assert d["reports"][0]["status"] == "Not Start Yet" and d["reports"][0]["report_date"] == ""
        o0 = _row(d, label)["ents"][OXY]
        r0 = _row(d, label)["ents"][REN]
        assert o0["current"] == o0["trc"] + o0["showroom"] and o0["showroom"] >= 1 and o0["difference"] >= 1
        r = app_client.post("/audits/scan-done", data={"report_date": DAY, "csrf_token": csrf}, headers={"X-CSRF-Token": csrf})
        assert r.status_code == 400                                         # nothing scanned yet

        # Entity is required; the scan is saved under the entity picked (Renew), not the tag's (OxyPC)
        base = {"report_date": DAY, "barcode": bc, "my_stage": stage, "my_location_id": show, "csrf_token": csrf}
        r = app_client.post("/audits/submit", data=base, headers={"X-CSRF-Token": csrf}).json()
        assert not r["ok"] and "Entity" in r["error"]
        r = app_client.post("/audits/submit", data={**base, "my_entity": "renew circuits"}, headers={"X-CSRF-Token": csrf}).json()
        assert r["ok"], r
        assert _q(f"select my_entity from audit_record_items where barcode = '{bc}' and audit_record_id in "
                  f"(select id from audit_records where report_date = '{DAY}')") == REN
        r = app_client.post("/audits/submit", data={**base, "barcode": "ZZ-MISS-FM1", "my_location_id": trc,
                                                    "my_entity": OXY}, headers={"X-CSRF-Token": csrf}).json()
        assert r["ok"] and r["missing"]

        d = app_client.get("/audits/matrix", params={"report_date": DAY}).json()
        assert d["status"] == "In progress" and d["reports"][0]["report_date"] == DAY
        o1, r1 = _row(d, label)["ents"][OXY], _row(d, label)["ents"][REN]
        assert r1["physical"] == r0["physical"] + 1 and o1["physical"] == o0["physical"]   # under the picked entity
        assert o1["current"] == o0["current"] and o1["difference"] == o0["difference"] - 1  # scanned: not a difference
        assert d["missing"][OXY] == 1 and d["missing"][REN] == 0
        assert d["reports"][0]["ents"][REN]["physical"] == 1

        r = app_client.post("/audits/scan-done", data={"report_date": DAY, "csrf_token": csrf}, headers={"X-CSRF-Token": csrf})
        assert r.json()["ok"]
        d = app_client.get("/audits/matrix", params={"report_date": DAY}).json()
        assert d["status"] == "Done"
        done = next(x for x in d["reports"] if x["date"] == DAY)
        assert done["status"] == "Done" and done["physical"] == 1 and done["ents"][REN]["physical"] == 1 and done["done_at"]
        assert sum(1 for x in d["reports"] if x["date"] == DAY) == 1        # no open row once Done

        # Scan Reports card: Date Range, Stage, Location filters (saved report keeps the detail)
        sr = lambda **kw: app_client.get("/audits/scan-reports", params={"date_from": DAY, "date_to": DAY, **kw}).json()
        rows = sr()["reports"]
        assert len(rows) == 1 and rows[0]["status"] == "Done" and rows[0]["ents"][REN]["physical"] == 1
        stage_key = _matrix_key(DeviceStage(stage)).value
        assert sr(stage=stage_key)["reports"][0]["ents"][REN]["physical"] == 1
        other = "ready_to_sale" if stage_key != "ready_to_sale" else "iqc"
        assert sr(stage=other)["reports"][0]["ents"][REN]["physical"] == 0
        assert sr(location=show)["reports"][0]["ents"][REN]["physical"] == 1
        assert sr(location=trc)["reports"][0]["ents"][REN]["physical"] == 0
        assert sr(location=show)["reports"][0]["ents"][OXY]["showroom"] >= 1
        assert sr(date_from="2031-02-01", date_to="2031-02-02")["reports"] == []

        r = app_client.get("/audits/matrix/export", params={"report_date": DAY})
        assert r.status_code == 200 and "Floor_Audit_Report" in r.headers["content-disposition"]
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(r.content))
        assert wb.sheetnames == ["Stage Matrix", "Current Tags", "Physical Tags", "Difference Tags", "Missing Tags"]
        mhead = [c.value for c in wb["Stage Matrix"][1]]
        i = mhead.index(f"{OXY} · TRC")
        assert mhead[0] == "Stage" and mhead[i:i + 5] == [f"{OXY} · TRC", f"{OXY} · Showroom", f"{OXY} · Current",
                                                          f"{OXY} · Physical", f"{OXY} · Difference"]
        for name in ("Current Tags", "Physical Tags", "Difference Tags", "Missing Tags"):
            head = [c.value for c in wb[name][1]]
            assert {"Current Stage", "Current Location", "Floor", "Entity"} <= set(head), name
        ph = [c.value for c in wb["Physical Tags"][1]]
        phys = [dict(zip(ph, [c.value for c in row])) for row in wb["Physical Tags"].iter_rows(min_row=2)]
        assert len(phys) == 1 and phys[0]["Tag Number"] == bc and phys[0]["Entity"] == OXY
        assert phys[0]["Audit/Physical Entity"] == REN and phys[0]["Match"] == "Entity differs"
        mh = [c.value for c in wb["Missing Tags"][1]]
        miss = [dict(zip(mh, [c.value for c in row])) for row in wb["Missing Tags"].iter_rows(min_row=2)]
        assert len(miss) == 1 and miss[0]["Floor"] == "TRC" and miss[0]["Audit/Physical Entity"] == OXY

        assert app_client.get("/audits/matrix/export", params={"group": "nope"}).status_code == 400
        page = app_client.get("/audits").text
        ent_opts = page.split('id="auditMyEntity"', 1)[1].split("</select>", 1)[0]
        assert f'value="{OXY}"' in ent_opts and f'value="{REN}"' in ent_opts and "Deshwal" not in ent_opts
        r = app_client.post("/audits/submit", data={**base, "barcode": "ZZ-X", "my_entity": "Deshwal"},
                            headers={"X-CSRF-Token": csrf}).json()
        assert not r["ok"]                                                  # not an audited entity
        for el in ('id="fmScanDone"', 'id="fmRefresh"', 'id="fmExport"', 'id="fmReports"', "Refresh - Data Update",
                   'id="auditMyEntity"'):
            assert el in page, el
        assert page.index('id="auditMyLocation"') < page.index('id="auditMyEntity"') < page.index('id="auditBarcodeInput"')
        assert page.index("auditRecordsTable") < page.index('id="fmBody"') < page.index('id="fmReports"')
        assert 'class="col-12 d-none" id="auditRecordsCardWrap"' in page        # Audit Records card hidden
        assert 'id="fmDatePick"' not in page                                   # matrix follows the form's Report Date
        for el in ('id="srFrom"', 'id="srTo"', 'id="srStage"', 'id="srLocation"'):
            assert el in page, el
        assert page.index('id="fmScanDone"') < page.index('id="fmExport"') < page.index('id="fmRefresh"')
        assert 'btn btn-sm btn-primary text-nowrap d-none" id="fmRefresh"' in page   # primary, hidden until data changes
        v1 = app_client.get("/audits/matrix/version").json()["version"]
        assert v1 == app_client.get("/audits/matrix", params={"report_date": DAY}).json()["version"]
        old_upd = _q(f"select updated_at from devices where id = '{did}'")
        _q(f"update devices set updated_at = now() + interval '2 day' where id = '{did}'")
        try:
            assert app_client.get("/audits/matrix/version").json()["version"] != v1
        finally:
            _q(f"update devices set updated_at = {'null' if old_upd in ('', 'None') else repr(old_upd)} where id = '{did}'")
    finally:
        _cleanup()
