"""Company Setting Bank Details (2026-12-02, Pankaj): Bank Name, Account
Number, Account Holder, Account Type, IFSC per company (app_settings,
company_bank:<id>, no schema change); printed in the Tax Invoice's Payment
Terms box for the sale's Billing Entity, with the sale's Notes."""
from tests.test_customise_grn import _q
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)


def test_bank_details_saved_and_on_invoice(app_client, make_user):  # noqa: F811
    sid = _q("select s.id from sales s join companies c on c.id = s.company_id where c.is_active limit 1")
    if not sid or sid == "None":
        return
    cid = _q(f"select company_id from sales where id = '{sid}'")
    row = _q(f"select company_name||'|'||coalesce(company_entity,'')||'|'||coalesce(company_address,'')||'|'||"
             f"coalesce(company_gstin,'')||'|'||coalesce(company_state,'')||'|'||coalesce(company_state_code,'')||'|'||"
             f"coalesce(company_phone,'')||'|'||coalesce(company_email,'') from companies where id = '{cid}'")
    name, ent, addr, gstin, state, sc, phone, email = row.split("|")
    terms = _q(f"select value from app_settings where key = 'company_terms:{cid}'")
    old_bank = _q(f"select value from app_settings where key = 'company_bank:{cid}'")
    try:
        u, pw = make_user("admin")
        _login(app_client, u, pw)
        csrf = app_client.cookies.get("csrf_token") or "dummy"
        r = app_client.post("/settings", data={
            "csrf_token": csrf, "company_id": cid, "company_name": name, "company_entity": ent,
            "company_address": addr, "company_gstin": gstin, "company_state": state,
            "company_state_code": sc, "company_phone": phone, "company_email": email,
            "payment_terms": "" if terms in (None, "None") else terms,
            "bank_name": "ZZ Test Bank", "account_number": "1234 5678 9012", "account_holder": "ZZ Holder",
            "account_type": "Current", "ifsc": "zztb0001234"}, headers={"X-CSRF-Token": csrf}, follow_redirects=False)
        assert r.status_code == 302, r.text[:300]
        assert 'value="ZZ Test Bank"' in app_client.get(f"/settings?edit={cid}").text
        html = app_client.get(f"/invoices/print/{sid}").text
        box = html.split("<h5>Payment Terms</h5>", 1)[1][:3000]
        assert "ZZ Test Bank" in box and "123456789012" in box and "ZZTB0001234" in box and "ZZ Holder" in box
    finally:
        if old_bank in (None, "None", ""):
            _q(f"delete from app_settings where key = 'company_bank:{cid}'")
        else:
            _q(f"update app_settings set value = $${old_bank}$$ where key = 'company_bank:{cid}'")
