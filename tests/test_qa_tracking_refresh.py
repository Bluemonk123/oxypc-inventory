"""Product Management kept current (2026-12-13, Pankaj).

* Release titles count fixes with the same rule as the weekly Defects (they
  said "0 fixes" since September, counting only "fix:" commits).
* Weekly Test Cases / Defects are never added twice (position-based codes
  re-added a row when a same-day item sorted in front of it).
* The latest automated test run (qa_docs/test_results.txt) is read for Test
  Case results and the Dashboard Pass Rate.
* Stage Flows and User Journeys describe today's app: Final QC without a
  hold, customer returns on RMA Devices, Support flows."""
import os
import tempfile

import services.qa_weekly as qw


def test_fix_rule_and_release_title_pattern():
    assert qw.is_fix("Fix Edit Device entity save") and qw.is_fix("Transfers delete fix")
    assert not qw.is_fix("Data fixes: L2 tags to Stock In")             # a Data Fixes card is not a bug fix
    m = qw._REL_TITLE.match("Nov 30-Dec 06 batch — 39 changes (0 fixes)")
    assert m and m.group("n") == "39" and m.group("f") == "0"


def test_test_run_summary_reads_the_results_file(monkeypatch):
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
        fh.write("#run|2026-12-13 22:10|abc1234|10|2|1\n"
                 "tests/test_a.py|5|0|0\ntests/test_b.py|5|2|1\n")
    monkeypatch.setattr(qw, "TEST_RESULTS", fh.name)
    try:
        r = qw.test_run_summary()
        assert r["passed"] == 10 and r["failed"] == 2 and r["commit"] == "abc1234"
        assert r["files"]["tests/test_b.py"] == (5, 2, 1)
    finally:
        os.unlink(fh.name)


def test_missing_results_file_is_not_an_error(monkeypatch):
    monkeypatch.setattr(qw, "TEST_RESULTS", "/nonexistent/test_results.txt")
    assert qw.test_run_summary() is None


def test_stage_flows_describe_todays_app():
    from routers.qa_uat import STAGE_WORKFLOWS, WORKFLOW_FLOWS
    by = {w["key"]: w for w in STAGE_WORKFLOWS}
    assert "Pass Hold / Fail Hold" not in by["final_qc"]["stages"]
    assert by["customer_return"]["title"].endswith("RMA Devices")
    assert "Sold stays Sold" in " ".join(by["regrn"]["stages"])
    assert {"tickets", "care_agent"} <= set(by)
    flow1 = " ".join(s[0] + s[2] for s in WORKFLOW_FLOWS[0]["steps"])
    assert "Pre-Sale QC" in flow1 and "RMA Devices" in flow1


def test_journeys_cover_new_steps_and_stay_consistent():
    from services.qa_journeys import MODULES, combined_columns
    steps = {m["key"]: [s[0] for s in m["steps"]] for m in MODULES}
    assert "Pre-Sale QC" in steps["q"] and "Repair a customer return" in steps["q"]
    assert "Help assistant" in steps["sy"] and "Install the app" in steps["u"]
    cols = combined_columns()
    assert len(cols) == len({(c["module"], c["step"][0]) for c in cols})   # every combined step is real and unique
