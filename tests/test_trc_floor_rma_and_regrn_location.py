"""TRC Floor rule + ReGRN location (2026-12-04, Pankaj).

* Stock In keeps the location it got from its GRN (IQC upload) or a ReGRN.
* Every move INTO L1/L2, L3/L4, Stress, Cosmetic, Final QC or RMA Devices —
  also from one repair stage to the next — puts the tag on TRC Floor.
* ReGRN's "Change location" is optional: ticked, tags take the location
  picked; not ticked, every tag keeps its location."""
import asyncio
import uuid

from tests.test_customise_grn import _q
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_form_field_maxlength import _run, ROOT


def _loc(did):
    """Latest logged location unit_id for a device."""
    return _q(f"select l.unit_id from device_location_logs g join storage_locations l on l.id = g.location_id "
              f"where g.device_id = '{did}' order by g.logged_at desc, g.id desc limit 1")


def test_moves_between_repair_stages_and_into_rma_go_to_trc():
    trc = _q("select id from storage_locations where unit_id = 'TRC-FLOOR'")
    show = _q("select id from storage_locations where unit_id = 'SHOWROOM-FLOOR'")
    did = _q("select id from devices where is_trashed is not true and current_stage = 'l1' limit 1")
    if not trc or trc == "None" or not show or show == "None" or not did or did == "None":
        return
    old_stage = "l1"
    uid = _q("select id from users limit 1")
    _q(f"insert into device_location_logs (id, device_id, location_id, action, actor_id, notes, logged_at) "
       f"values (gen_random_uuid(), '{did}', '{show}', 'moved', '{uid}', 'zz trc rma test', "
       f"coalesce((select max(logged_at) from device_location_logs where device_id = '{did}'), now()) + interval '1 millisecond')")
    try:
        assert _loc(did) == "SHOWROOM-FLOOR"
        for stage in ("qc_check", "rma"):                     # repair -> repair, then -> RMA
            out = _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
import services.repair_location  # noqa: F401  (the TRC Floor rule, loaded by the app at startup)
from database import AsyncSessionLocal
from models.device import Device, DeviceStage
async def main():
    async with AsyncSessionLocal() as db:
        d = await db.get(Device, "{did}")
        d.current_stage = DeviceStage("{stage}")
        await db.commit()
        print("ok")
asyncio.run(main())
""")
            assert out.splitlines()[-1] == "ok", out
            assert _loc(did) == "TRC-FLOOR", stage
            # put it back on the showroom for the next step
            _q(f"insert into device_location_logs (id, device_id, location_id, action, actor_id, notes, logged_at) "
               f"values (gen_random_uuid(), '{did}', '{show}', 'moved', '{uid}', 'zz trc rma test', "
               f"(select max(logged_at) from device_location_logs where device_id = '{did}') + interval '1 millisecond')")
    finally:
        _q(f"update devices set current_stage = '{old_stage}' where id = '{did}'")
        _q(f"delete from device_location_logs where device_id = '{did}' and (notes = 'zz trc rma test' or (notes like 'Auto: entered%' and logged_at > (select min(logged_at) from device_location_logs where device_id = '{did}' and notes = 'zz trc rma test')))")


def test_regrn_change_location_is_optional(app_client, make_user):  # noqa: F811
    show = _q("select id from storage_locations where unit_id = 'SHOWROOM-FLOOR'")
    trc = _q("select id from storage_locations where unit_id = 'TRC-FLOOR'")
    lot = _q("select id from lots limit 1")
    if not show or show == "None" or not trc or trc == "None" or not lot or lot == "None":
        return
    sfx = uuid.uuid4().hex[:6].upper()
    gid, gnum = str(uuid.uuid4()), "ZZLG" + sfx
    did, bc = str(uuid.uuid4()), "ZZLOC" + sfx
    uid = _q("select id from users limit 1")
    _q(f"insert into grn_imports (id, grn_number, invoice_number, entity, location_id, is_deleted) values "
       f"('{gid}', '{gnum}', 'INV-{gnum}', 'OxyPC Computers', '{show}', false)")
    _q(f"insert into devices (id, barcode, lot_id, current_stage, is_active, is_trashed, location_id) "
       f"values ('{did}', '{bc}', '{lot}', 'stock_in', true, false, '{trc}')")
    _q(f"insert into device_location_logs (id, device_id, location_id, action, actor_id, notes, logged_at) "
       f"values (gen_random_uuid(), '{did}', '{trc}', 'assigned', '{uid}', 'zz start', now() - interval '1 hour')")
    try:
        u, pw = make_user("admin")
        _login(app_client, u, pw)
        csrf = app_client.cookies.get("csrf_token") or "dummy"
        H = {"X-CSRF-Token": csrf}
        # Not ticked: GRN's SHOWROOM location is NOT applied
        r = app_client.post("/entity-movement/change-entities", data={"tags": bc, "grn_id": gid, "csrf_token": csrf},
                            headers=H, follow_redirects=False)
        assert r.status_code == 302 and "success" in r.headers["location"], r.headers["location"]
        assert _loc(did) == "TRC-FLOOR"
        assert _q(f"select grn_number from devices where id = '{did}'") == gnum
        # Ticked, no location picked: falls back to the GRN's Location ID
        r = app_client.post("/entity-movement/change-entities",
                            data={"tags": bc, "grn_id": gid, "change_location": "1", "csrf_token": csrf},
                            headers=H, follow_redirects=False)
        assert r.status_code == 302 and "success" in r.headers["location"], r.headers["location"]
        assert _loc(did) == "SHOWROOM-FLOOR"
        assert _q(f"select current_stage from devices where id = '{did}'") == "ready_to_sale"   # Showroom rule
        # Ticked with a location picked: that one
        r = app_client.post("/entity-movement/change-entities",
                            data={"tags": bc, "grn_id": gid, "change_location": "1", "location_id": trc, "csrf_token": csrf},
                            headers=H, follow_redirects=False)
        assert r.status_code == 302 and "success" in r.headers["location"], r.headers["location"]
        assert _loc(did) == "TRC-FLOOR"
        # Repair line (2026-12-06): ticked, an L1 tag still keeps its TRC location
        _q(f"update devices set current_stage = 'l1' where id = '{did}'")
        r = app_client.post("/entity-movement/change-entities",
                            data={"tags": bc, "grn_id": gid, "change_location": "1", "location_id": show, "csrf_token": csrf},
                            headers=H, follow_redirects=False)
        assert r.status_code == 302 and "kept+their+TRC+location" in r.headers["location"].replace("%20", "+"), r.headers["location"]
        assert _loc(did) == "TRC-FLOOR"
        assert _q(f"select grn_number from devices where id = '{did}'") == gnum
        page = app_client.get("/entity-movement").text
        assert 'id="ce_chg_loc"' in page and 'id="ce_loc"' in page and f'data-loc="{show}"' in page
    finally:
        _q(f"delete from grn_stocked_tags where barcode_key = '{bc}'")
        _q(f"delete from device_location_logs where device_id = '{did}'")
        _q(f"delete from stage_movements where device_id = '{did}'")   # Showroom rule (2026-12-06) logs a move to Ready to Sale
        _q(f"delete from work_orders where device_id = '{did}'")
        _q(f"delete from devices where id = '{did}'")
        _q(f"delete from grn_imports where id = '{gid}'")
