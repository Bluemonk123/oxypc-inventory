"""Document barcodes in the top bar search (2026-12-03, Pankaj): scanning the
barcode on a Tax Invoice / Delivery Challan (Invoice Number) or on a Rental
Summary / Returnable Summary / Returnable Challan (Rental Number) returns the
document's details, links to its printed documents and its tags."""
from tests.test_customise_grn import _q
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)

RID = "11111111-2222-3333-4444-5555555555a1"


def _cleanup():
    _q(f"delete from rental_items where rental_id = '{RID}'")
    _q(f"delete from rental_records where id = '{RID}'")


def test_invoice_number_returns_details_and_both_documents(app_client, make_user):  # noqa: F811
    inv = _q("select invoice_no from sales where coalesce(invoice_no,'') <> '' limit 1")
    if not inv or inv == "None":
        return
    u, pw = make_user("admin")
    _login(app_client, u, pw)
    d = app_client.get("/invoices/api/by-number", params={"q": inv}).json()
    assert d["found"] and d["kind"] == "invoice" and d["label"] == "Invoice"
    assert [x[0] for x in d["docs"]] == ["Tax Invoice", "Delivery Challan"]
    assert d["docs"][0][1].startswith("/invoices/print/") and d["docs"][1][1].startswith("/invoices/waybill/")
    assert any(k == "Invoice Date" for k, _ in d["info"])


def test_returnable_number_returns_summary_and_challan(app_client, make_user):  # noqa: F811
    dev = _q("select id||'|'||barcode from devices limit 1")
    if not dev or dev == "None":
        return
    did, bc = dev.split("|", 1)
    _cleanup()
    try:
        _q(f"insert into rental_records (id, rental_number, status, bill_type, person_name, customer_company, "
           f"duration_value, duration_unit, start_date, end_date, total_quantity, total_price, created_at, rental_type, "
           f"delivery_challan, city, state) values ('{RID}', 'RTB-ZZ-0001', 'active', 'business', 'Asha ZZ', 'ZZ Corp', "
           f"10, 'days', current_date, current_date + 10, 1, 0, now(), 'returnable', 'DC-ZZ-9', 'Delhi', 'Delhi')")
        _q(f"insert into rental_items (id, rental_id, device_id, barcode, make, model, grade, ram, storage) "
           f"values (gen_random_uuid(), '{RID}', '{did}', '{bc}', 'HP', 'ZZ Book', 'A', '16 GB', '512 GB')")
        u, pw = make_user("admin")
        _login(app_client, u, pw)
        d = app_client.get("/invoices/api/by-number", params={"q": "rtb-zz-0001"}).json()
        assert d["found"] and d["kind"] == "returnable" and d["number"] == "RTB-ZZ-0001"
        assert [x[0] for x in d["docs"]] == ["Returnable Summary", "Returnable Challan", "Open Returnable"]
        assert d["docs"][1][1] == f"/rentals/{RID}/challan"
        info = dict(d["info"])
        assert info["Customer"] == "ZZ Corp" and info["Person"] == "Asha ZZ" and info["DC No."] == "DC-ZZ-9"
        assert d["count"] == 1 and d["tags"][0]["barcode"] == bc and d["tags"][0]["sale_number"] == "A"
        assert d["columns"] == ["Grade", "RAM · Storage"]

        _q(f"update rental_records set rental_type = 'rental' where id = '{RID}'")
        d = app_client.get("/invoices/api/by-number", params={"q": "RTB-ZZ-0001"}).json()
        assert d["kind"] == "rental" and [x[0] for x in d["docs"]] == ["Rental Summary", "Open Rental"]
    finally:
        _cleanup()
