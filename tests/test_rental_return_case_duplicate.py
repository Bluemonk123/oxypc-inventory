"""Rental Return lookup (2026-12-03): when the same Tag Number exists twice with
a different letter case (…L0904 / …l0904), the tag on the open rental is found
whichever spelling is scanned."""
from tests.test_customise_grn import _q
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)

RID = "11111111-2222-3333-4444-5555555555d1"


def _cleanup():
    _q(f"delete from rental_items where rental_id = '{RID}'")
    _q(f"delete from rental_records where id = '{RID}'")
    _q("delete from devices where upper(barcode) = 'ZZRENTCASE-L0904'")


def test_lookup_finds_the_rented_spelling(app_client, make_user):  # noqa: F811
    lot = _q("select id from lots limit 1")
    if not lot or lot == "None":
        return
    _cleanup()
    try:
        for bc, ago in (("ZZRENTCASE-L0904", "2 days"), ("ZZRENTCASE-l0904", "1 day")):
            _q(f"insert into devices (id, barcode, lot_id, brand, model, current_stage, is_trashed, created_at) "
               f"values (gen_random_uuid(), '{bc}', '{lot}', 'HP', 'X', 'on_rent', false, now() - interval '{ago}')")
        did = _q("select id from devices where barcode = 'ZZRENTCASE-l0904'")      # the rented one is the newer spelling
        _q(f"insert into rental_records (id, rental_number, status, bill_type, person_name, duration_value, duration_unit, "
           f"start_date, end_date, total_quantity, total_price, created_at, rental_type) values ('{RID}', 'RNT-ZZ-CASE', "
           f"'active', 'individual', 'ZZ', 1, 'months', current_date, current_date + 30, 1, 100, now(), 'rental')")
        _q(f"insert into rental_items (id, rental_id, device_id, barcode) values (gen_random_uuid(), '{RID}', '{did}', 'ZZRENTCASE-l0904')")
        u, pw = make_user("admin")
        _login(app_client, u, pw)
        for typed in ("ZZRENTCASE-L0904", "zzrentcase-l0904"):
            d = app_client.get("/rentals/return/lookup", params={"barcode": typed}).json()
            assert d["ok"], (typed, d)
            assert d["tag"]["barcode"] == "ZZRENTCASE-l0904" and d["rental"]["number"] == "RNT-ZZ-CASE"
    finally:
        _cleanup()
