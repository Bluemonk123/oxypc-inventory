"""Team Attendance CSV (2026-12-30, Pankaj): Role and Report To columns instead
of Username."""
import csv
import io

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_rental_doc_numbers import _run


def test_csv_has_role_and_report_to(app_client, make_user):  # noqa: F811
    boss, p = make_user("admin")
    emp, _ = make_user("l1_engineer")
    lone, _ = make_user("sales")
    _run(f"""
from datetime import date, datetime
from models.attendance import Attendance
from models.user import User
await db.execute(text("update users set reports_to = '{boss}' where username = '{emp}'"))
await db.execute(text("update users set full_name = 'Boss Name' where username = '{boss}'"))
for u in ("{emp}", "{lone}"):
    uid = (await db.execute(select(User.id).where(User.username == u))).scalar()
    db.add(Attendance(user_id=uid, username=u, full_name="Emp " + u, date=date(2019, 5, 6), status="present",
                      check_in=datetime(2019, 5, 6, 10, 20)))
await db.commit()
""")
    try:
        _login(app_client, boss, p)
        r = app_client.get("/attendance/report", params={"date_from": "2019-05-06", "date_to": "2019-05-06", "export": "csv"})
        rows = list(csv.reader(io.StringIO(r.text)))
        assert rows[0] == ["Date", "Full Name", "Role", "Report To", "Check In", "Check Out", "Duration", "Status", "Notes", "Marked By"]
        by = {x[1]: x for x in rows[1:]}
        assert by["Emp " + emp][2:5] == ["L1/L2 Engineer", "Boss Name", "10:20"]
        assert by["Emp " + lone][3] == ""
    finally:
        _run("await db.execute(text(\"delete from attendance where date = '2019-05-06'\"))\nawait db.commit()")
