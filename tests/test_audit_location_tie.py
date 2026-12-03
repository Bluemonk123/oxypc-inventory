"""Physical Audits (2026-12-03): two location log rows with the same latest time
must not count the tag twice (Floor Audit showed 3 more than All Inventory)."""
from tests.test_customise_grn import _q
from tests.test_form_field_maxlength import _run, ROOT


def _cleanup():
    _q("delete from device_location_logs where notes = 'zz tie test'")


def test_tied_latest_logs_count_once():
    locs = _q("select string_agg(id::text, ',') from (select id from storage_locations where zone = 'workshop' limit 2) t")
    dev = _q("select id||'|'||barcode from devices where is_trashed is not true and is_active is not false "
             "and current_stage not in ('sold','grn') and lot_id is not null "
             "and entity in ('OxyPC Computers', 'Renew Circuits') limit 1")
    uid = _q("select id from users limit 1")
    if not locs or locs.count(",") != 1 or not dev or dev == "None":
        return
    l1, l2 = locs.split(",")
    did, bc = dev.split("|", 1)
    _cleanup()
    try:
        for loc in (l1, l2):
            _q(f"insert into device_location_logs (id, device_id, location_id, action, actor_id, notes, logged_at) "
               f"values (gen_random_uuid(), '{did}', '{loc}', 'moved', '{uid}', 'zz tie test', '2099-01-01 10:00:00')")
        out = _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from datetime import date
from database import AsyncSessionLocal
from utils.hidden_tags import hidden_tags_scope
from routers.physical_audits import _floor_data
async def main():
    with hidden_tags_scope(True):
        async with AsyncSessionLocal() as db:
            d = await _floor_data(db, date.today())
            print(sum(1 for c in d["cells"].values() for x in c["current"] if x.barcode == "{bc}"))
asyncio.run(main())
""")
        assert out.splitlines()[-1] == "1", out
    finally:
        _cleanup()
