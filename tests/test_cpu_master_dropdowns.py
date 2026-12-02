"""CPU fields on Add New Device and Edit Device (2026-12-02, Pankaj):
CPU Brand · CPU Processor · CPU Generation, in that order, as search + select
dropdowns filled from Master Data (processor_brand / processor_series /
generation). An older free-text value not in the list is kept selected."""
import re

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_form_field_maxlength import _cleanup, _run, ROOT


def _cpu_block(html):
    i = html.index(">CPU Brand<")
    return html[i:i + 6000]


def _order_and_selects(html):
    blk = _cpu_block(html)
    assert blk.index(">CPU Brand<") < blk.index(">CPU Processor<") < blk.index(">CPU Generation<")
    for name in ("cpu_make", "cpu", "generation"):
        assert re.search(rf'<select name="{name}"[^>]*data-search[^>]*data-keep-value', blk), name
    assert "CPU Make<" not in html and "CPU / Processor<" not in html and ">Generation<" not in html
    return blk


def test_add_new_device_cpu_dropdowns(app_client, make_user):  # noqa: F811
    from utils.master_data import master_options
    user, pw = make_user("admin")
    _login(app_client, user, pw)
    blk = _order_and_selects(app_client.get("/iqc/new").text)
    for v in master_options("processor_series")[:3]:
        assert f'<option value="{v}"' in blk


def test_edit_device_keeps_old_free_text_value(app_client, make_user):  # noqa: F811
    barcode = "ZZCPU-DD-1"
    _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import select
from database import AsyncSessionLocal
from models.lot import Lot
from models.device import Device
async def main():
    async with AsyncSessionLocal() as db:
        lot = (await db.execute(select(Lot).limit(1))).scalars().first()
        db.add(Device(barcode="{barcode}", lot_id=lot.id, brand="X", model="Y",
                      cpu="ZZ-OLD-CPU", cpu_make="ZZ-OLD-MAKE", generation="ZZ9TH"))
        await db.commit()
asyncio.run(main())
""")
    try:
        user, pw = make_user("admin")
        _login(app_client, user, pw)
        blk = _order_and_selects(app_client.get(f"/devices/{barcode}/edit").text)
        for v in ("ZZ-OLD-CPU", "ZZ-OLD-MAKE", "ZZ9TH"):
            assert f'<option value="{v}" selected>' in blk, v
    finally:
        _cleanup(barcode)


def test_master_data_labels():
    from routers.master import CATEGORIES
    labels = {k: lbl for k, lbl, _ in CATEGORIES}
    assert labels["processor_brand"] == "CPU Brands"
    assert labels["processor_series"] == "CPU Processor"
    assert labels["generation"] == "CPU Generation"
