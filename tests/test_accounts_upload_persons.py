"""Bulk Upload Accounts CSV (2026-12-02, Pankaj): person_name / person_phone /
person_email add a person to the row's Location with Role "Others";
source_type / buyer_type are no longer read or shown."""
from tests.test_customise_grn import _q
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)

CSV = (
    "company_name,email,location_address,location_city,location_state,location_email,"
    "person_name,person_phone,person_email,contact_type,source_type,buyer_type,gstin\n"
    "ZZUP Acme,acc@zzup.test,12 Nehru Place,Delhi,Delhi,b1@zzup.test,Raj ZZ,9000000001,raj@zzup.test,buyer,trader,dealer,\n"
    "ZZUP Acme,,45 MG Road,Gurgaon,Haryana,,Amit ZZ,9000000002,,,,,\n"
    "ZZUP Acme,,45 MG Road,Gurgaon,Haryana,,Amit ZZ,9000000002,,,,,\n"
    "ZZUP NoLoc,,,,,,Lone ZZ,9000000003,,supplier,,,\n"
    "ZZUP OneMail,,1 Ring Rd,Delhi,Delhi,,Mona ZZ,9000000004,mona@zzup.test,buyer,,,\n"
    "ZZUP CoMail,co@zzup.test,2 Ring Rd,Delhi,Delhi,,Ravi ZZ,9000000005,,buyer,,,\n"
)


def _cleanup():
    _q("delete from crm_contact_numbers where contact_id in (select id from crm_contacts where company_name like 'ZZUP %')")
    _q("delete from crm_contact_locations where contact_id in (select id from crm_contacts where company_name like 'ZZUP %')")
    _q("delete from crm_contacts where company_name like 'ZZUP %'")


def test_upload_creates_persons_with_role_others(app_client, make_user):  # noqa: F811
    _cleanup()
    try:
        u, pw = make_user("admin")
        _login(app_client, u, pw)
        page = app_client.get("/crm/contacts/upload").text
        assert "person_name" in page and "person_phone" in page and "person_email" in page
        assert "source_type" not in page and "buyer_type" not in page
        csrf = app_client.cookies.get("csrf_token") or "dummy"
        r = app_client.post("/crm/contacts/upload", data={"csrf_token": csrf},
                            files={"file": ("a.csv", CSV.encode(), "text/csv")}, headers={"X-CSRF-Token": csrf})
        assert r.status_code == 200, r.text[:300]
        assert "Persons Added" in r.text and "Lone ZZ" in r.text   # no-location person reported
        rows = _q("select string_agg(n.person_name||'/'||n.person_role||'/'||coalesce(n.phone,'')||'/'||"
                  "coalesce(n.email,'')||'/'||l.city, ',' order by n.person_name) from crm_contact_numbers n "
                  "join crm_contact_locations l on l.id = n.location_id "
                  "join crm_contacts c on c.id = n.contact_id where c.company_name like 'ZZUP %'")
        # One email fills both: Ravi's blank person_email takes the row's Company email;
        # Mona's person_email fills the new Account's blank email; Amit's row has neither
        assert rows == ("Amit ZZ/Others/9000000002//Gurgaon,Mona ZZ/Others/9000000004/mona@zzup.test/Delhi,"
                        "Raj ZZ/Others/9000000001/raj@zzup.test/Delhi,Ravi ZZ/Others/9000000005/co@zzup.test/Delhi"), rows
        assert _q("select email from crm_contacts where company_name = 'ZZUP OneMail'") == "mona@zzup.test"
        acc = _q("select coalesce(source_type,'-')||'|'||coalesce(buyer_type,'-')||'|'||contact_person "
                 "from crm_contacts where company_name = 'ZZUP Acme'")
        assert acc == "-|-|Raj ZZ", acc
        assert _q("select count(*) from crm_contacts where company_name = 'ZZUP NoLoc'") == "1"
    finally:
        _cleanup()
