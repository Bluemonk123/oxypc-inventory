"""Total Inventories dashboard cards (2026-12-31, Pankaj): the As-Is lot number
and the Recently added model open their tags; no Status column, no View button.
The popup uses the page's filters, so its rows match the card's number."""
import uuid

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_rental_doc_numbers import _run


def test_cards_open_their_tags(app_client, make_user):  # noqa: F811
    sfx = uuid.uuid4().hex[:6].upper()
    _run(f"""
lot = (await db.execute(text("select id from lots limit 1"))).scalar()
for i, (st, ent) in enumerate((("iqc", "OxyPC"), ("ready_to_sale", "OxyPC"), ("sold", "OxyPC"), ("iqc", "Renew Circuits"))):
    db.add(Device(id=uuid.uuid4(), barcode="IBC{sfx}" + str(i), lot_id=lot, current_stage=DeviceStage(st), entity=ent,
                  sub_lot_number="AL-{sfx}", model="Model & {sfx}"))
await db.commit()
""")
    try:
        u, p = make_user("admin")
        _login(app_client, u, p)
        qs = "?entity=OxyPC&fs=1&exclude_sold=1"
        page = app_client.get("/devices" + qs).text
        asis = page.split("As-Is lots", 1)[1].split("Recently added", 1)[0]
        assert f'data-sub-lot="AL-{sfx}"' in asis and "Selling" not in asis and "Not sold yet" not in asis
        recent = page.split(">Recently added<", 1)[1].split('id="recentTagsModal"', 1)[0]
        assert f'data-model="Model &amp; {sfx}"' in recent and "dash-view-btn" not in recent
        since = recent.split(f'data-model="Model &amp; {sfx}"', 1)[1].split('data-since="', 1)[1].split('"', 1)[0]
        # Only lots of the As-Is Lot table: Renew Circuits has just an IQC tag of this lot
        other = app_client.get("/devices?entity=Renew+Circuits&fs=1").text
        assert f'data-sub-lot="AL-{sfx}"' not in other
        rows = app_client.get("/devices/recent-tags", params={"sub_lot": f"AL-{sfx}", "pf": qs}).json()["rows"]
        assert {r["tag"] for r in rows} == {f"IBC{sfx}0", f"IBC{sfx}1", f"IBC{sfx}2"}       # sold kept, other entity not
        assert "Sold" in {r["stage"] for r in rows}
        rows = app_client.get("/devices/recent-tags", params={"model": f"Model & {sfx}", "since": since, "pf": qs}).json()["rows"]
        assert {r["tag"] for r in rows} == {f"IBC{sfx}0", f"IBC{sfx}1"}                      # Active Stock Only
    finally:
        _run(f"await db.execute(text(\"delete from devices where barcode like 'IBC{sfx}%'\"))\nawait db.commit()")
