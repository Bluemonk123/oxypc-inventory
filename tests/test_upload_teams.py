"""Upload Teams (2026-12-02, Pankaj): Accounts List button → grid of GST,
Address, City, State, Person Role, Person Name, Person Phone, Person Email.
Adds Locations and people to existing Accounts (by GST). State and Person Role
are dropdowns ("Select value") from Master Data; Person Role on Account
Create / Edit comes from Master Data "crm_person_role" too."""
from tests.test_customise_grn import _q
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)

GST = "07ZZTMS1234Z1Z9"


def _cleanup():
    _q("delete from crm_contact_numbers where contact_id in (select id from crm_contacts where company_name = 'ZZTEAM Co')")
    _q("delete from crm_contact_locations where contact_id in (select id from crm_contacts where company_name = 'ZZTEAM Co')")
    _q("delete from crm_contacts where company_name = 'ZZTEAM Co'")
    _q("delete from master_data where category = 'crm_person_role' and value like 'ZZ %'")


def _rows(*rows):
    data = {k + "[]": [] for k in ("gstin", "address", "city", "state", "person_role",
                                    "person_name", "person_phone", "person_email")}
    for r in rows:
        for k, v in zip(("gstin", "address", "city", "state", "person_role", "person_name", "person_phone", "person_email"), r):
            data[k + "[]"].append(v)
    return data


def test_upload_teams_grid_and_master_roles(app_client, make_user):  # noqa: F811
    _cleanup()
    had_roles = _q("select count(*) from master_data where category = 'crm_person_role'")
    try:
        _q(f"insert into crm_contacts (id, contact_code, company_name, gstin, is_trashed, consent_recorded, do_not_contact, "
           f"kyc_verified, credit_verified) values (gen_random_uuid(), 'ZZTEAM-1', 'ZZTEAM Co', '{GST}', false, false, false, false, false)")
        cid = _q("select id from crm_contacts where company_name = 'ZZTEAM Co'")
        u, pw = make_user("admin")
        _login(app_client, u, pw)

        assert 'href="/crm/contacts/upload-teams"' in app_client.get("/crm/contacts").text
        page = app_client.get("/crm/contacts/upload-teams").text
        assert page.count('<option value="">Select value</option>') >= 4   # State + Role, row + template
        assert 'name="person_role[]"' in page and 'name="state[]"' in page

        csrf = app_client.cookies.get("csrf_token") or "dummy"
        r = app_client.post("/crm/contacts/upload-teams", headers={"X-CSRF-Token": csrf}, data={
            "csrf_token": csrf, **_rows(
                (GST.lower(), "1 Ring Rd", "Delhi", "Delhi", "Director", "Asha ZZ", "9100000001", "asha@zz.test"),
                (GST, "1 Ring Rd", "Delhi", "Delhi", "Finance", "Bina ZZ", "9100000002", ""),
                (GST, "9 MG Rd", "Gurgaon", "Haryana", "", "Chetan ZZ", "9100000003", ""),
                (GST, "9 MG Rd", "Gurgaon", "Haryana", "", "Chetan ZZ", "9100000003", ""),      # same person: skipped
                ("07NOPE0000N1Z0", "x", "Delhi", "Delhi", "", "Nobody", "1", ""),             # unknown GST
                (GST, "2 Rd", "Delhi", "Delhi", "Wizard", "Bad Role", "9100000009", ""))})    # role not in list
        assert r.status_code == 200, r.text[:300]
        t = r.text
        assert "no account found for GSTIN 07NOPE0000N1Z0" in t and "Person Role &#39;Wizard&#39;" in t
        assert 'value="Bad Role"' in t and 'value="Asha ZZ"' not in t   # only failed rows come back
        got = _q("select string_agg(l.city||'/'||coalesce(n.person_role,'-')||'/'||n.person_name, ',' order by n.person_name) "
                 f"from crm_contact_numbers n join crm_contact_locations l on l.id = n.location_id where n.contact_id = '{cid}'")
        assert got == "Delhi/Director/Asha ZZ,Delhi/Finance/Bina ZZ,Gurgaon/-/Chetan ZZ", got
        assert _q(f"select count(*) from crm_contact_locations where contact_id = '{cid}'") == "2"

        # Person Role on Account Create / Edit follows Master Data once it has values
        if had_roles == "0":
            _q("insert into master_data (id, category, value, is_active, display_order) "
               "values (gen_random_uuid(), 'crm_person_role', 'ZZ Buyer Head', true, 1)")
            assert '<option value="ZZ Buyer Head">' in app_client.get("/crm/contacts/new").text
            edit = app_client.get(f"/crm/contacts/{cid}/edit").text
            assert '<option value="ZZ Buyer Head">' in edit
            assert '<option value="Director" selected>' in edit   # saved role not in the list stays selected
    finally:
        _cleanup()
