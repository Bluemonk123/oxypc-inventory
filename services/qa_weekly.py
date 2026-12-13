"""QA tracking kept current, one week at a time (2026-11-05, Pankaj).

The QA Requirements / Test Cases / Defects pages are database records that
used to be added by hand-run seed scripts, so they stopped at 16 July
(REQ-255) while the work went on. Releases already track themselves
(routers/qa_uat.py auto_track_releases). This does the same for the rest,
from the same real data:

  * qa_docs/changelog.txt — every commit (sha|date|subject), written by
    _gen_qa_changelog.py before each push (production has no .git);
  * qa_docs/test_index.txt — every test file with the date it was added and
    its first docstring line (date|path|summary), written by the same script.

Per week (Monday-Sunday) after CUTOFF:
  * Requirement  REQ-2026-W45   one per week — the week's changes listed;
                 Done once the week is over, In Progress for the current week
                 (refreshed on every startup until the week closes);
  * Test Cases   TC-2026-W45-01…  one per automated test file added that week,
                 linked to the week's requirement;
  * Defects      BUG-2026-W45-01… one per bug fix in that week's commits
                 (a commit listing several items is split on ";"), Closed.

Idempotent by code; called from main.py's startup event after the releases.
"""
from __future__ import annotations

import os
import re
from collections import Counter
from datetime import date, datetime, timedelta

CUTOFF = "2026-07-16"            # the last hand-seeded requirement's date (REQ-255)
CREATED_BY = "system-auto"
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_INDEX = os.path.join(_ROOT, "qa_docs", "test_index.txt")

_FIX = re.compile(r"(?<!data )(?<!-)\b(fix(es|ed)?|bug|broken|not (working|saving|showing|opening)|crash|error|500|wrong|missing|"
                  r"failed|failing|regression)\b", re.I)

# keyword -> module (first match wins; checked against the change text)
_MODULES = [
    (r"\bqa\b|requirement|test case|journey|uat|release", "QA"),
    (r"final qc|stress|\bqc\b|pre-sale", "Quality Check"),
    (r"\biqc\b|oxyqc|inspection", "IQC"),
    (r"cosmetic|paint", "Cosmetic"),
    (r"\bl1\b|\bl2\b|\bl3\b|\bl4\b|repair|engineer|workid|work id|production manager", "Repair & Production"),
    (r"spare|part[s ]|harvest|crate|\bpna\b|parts grn", "Spare Parts"),
    (r"\bgrn\b|lot\b|re-?grn|stock in", "GRN & Lots"),
    (r"sale|invoice|quotation|dealer|telecall|dispatch|block tag", "Sales & Dealers"),
    (r"crm|contact|sourcing|opportunit", "CRM"),
    (r"ticket|care|warranty|return", "Care & Returns"),
    (r"trash|inventory|stock|transfer|location|audit|bucket|scrap", "Inventory"),
    (r"pric|calculator|hardware|competitor", "Pricing"),
    (r"permission|role|rbac|login|user|attendance|csrf", "Users & Access"),
    (r"dashboard|tile|report|export|global table|date", "Dashboards & Reports"),
]


def _module(text: str) -> str:
    t = text.lower()
    for rx, name in _MODULES:
        if re.search(rx, t):
            return name
    return "Cross-module"


def _week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _code(ws: date) -> str:
    y, w, _ = ws.isocalendar()
    return f"{y}-W{w:02d}"


def _commits(after: str) -> list:
    """[(date, subject)] oldest first, from git or qa_docs/changelog.txt."""
    from routers.qa_uat import _auto_commits_since
    # _auto_commits_since strips "fix:" style prefixes into a category; keep
    # the category so a "fix:" commit still counts as a fix.
    out = []
    for e in _auto_commits_since(after):
        if e["date"] <= after:
            continue
        msg = e["msg"]
        if e.get("category") == "Bug Fix" and not _FIX.search(msg):
            msg = "Fix: " + msg
        out.append((date.fromisoformat(e["date"]), msg))
    return sorted(out)


def _tests(after: str) -> list:
    """[(date, path, summary)] for test files added after `after`."""
    rows = []
    try:
        with open(TEST_INDEX, encoding="utf-8") as fh:
            for line in fh:
                parts = line.rstrip("\n").split("|", 2)
                if len(parts) == 3 and parts[0] > after:
                    rows.append((date.fromisoformat(parts[0]), parts[1], parts[2]))
    except (OSError, ValueError):
        return []
    return sorted(rows)


def _split_fixes(subject: str) -> list:
    parts = [p.strip(" .") for p in re.split(r";\s+|\s+\+\s+", subject) if p.strip(" .")]
    return [p for p in parts if _FIX.search(p)]


def _title_from_test(path: str, summary: str) -> str:
    if summary:
        return summary[:200]
    name = os.path.basename(path)[5:-3].replace("_", " ")
    return name[:1].upper() + name[1:200]


def weekly_plan(today: date | None = None) -> list:
    """One dict per week with commits after CUTOFF: {start, end, code,
    current, commits:[(date, subject)], tests:[(date, path, summary)],
    fixes:[(date, text)]}. Pure — no database."""
    today = today or date.today()
    weeks: dict = {}
    for d, s in _commits(CUTOFF):
        weeks.setdefault(_week_start(d), {"commits": [], "tests": []})["commits"].append((d, s))
    for d, p, summ in _tests(CUTOFF):
        weeks.setdefault(_week_start(d), {"commits": [], "tests": []})["tests"].append((d, p, summ))
    this_week = _week_start(today)
    plan = []
    for ws in sorted(weeks):
        w = weeks[ws]
        fixes = [(d, f) for d, s in w["commits"] for f in _split_fixes(s)]
        plan.append({"start": ws, "end": ws + timedelta(days=6), "code": _code(ws),
                     "current": ws >= this_week, "commits": w["commits"], "tests": w["tests"],
                     "fixes": fixes})
    return plan


async def auto_track_weekly_qa(db) -> dict:
    """Create / refresh the weekly Requirement, Test Cases and Defects.
    Returns {"requirements": n, "test_cases": n, "defects": n} created."""
    from sqlalchemy import select
    from models.qa_uat import (
        QADefect, QARelease, QARequirement, QATestCase, QAUATScenario, DefectPriority, DefectSeverity, DefectStatus,
        RequirementPriority, RequirementSource, RequirementStatus, TestCaseStatus, TestCaseType, UATStatus,
    )
    from utils.timezone import app_now

    plan = weekly_plan(app_now().date())
    if not plan:
        return {"requirements": 0, "test_cases": 0, "defects": 0, "uat": 0}
    now = app_now()
    reqs = {r.req_code: r for r in (await db.execute(
        select(QARequirement).where(QARequirement.req_code.like("REQ-____-W%")))).scalars().all()}
    _tc_rows = (await db.execute(select(QATestCase.tc_code, QATestCase.steps).where(
        QATestCase.tc_code.like("TC-____-W%")))).all()
    tcs = {c for c, _s in _tc_rows}
    tc_paths = {st for _c, st in _tc_rows if st}
    _bug_rows = (await db.execute(select(QADefect.defect_code, QADefect.title).where(
        QADefect.defect_code.like("BUG-____-W%")))).all()
    bugs = {c for c, _t in _bug_rows}
    bug_titles = {(c[4:12], t) for c, t in _bug_rows}
    uats = {u.uat_code: u for u in (await db.execute(select(QAUATScenario).where(
        QAUATScenario.uat_code.like("UAT-____-W%")))).scalars().all()}
    releases = [(r.version, r.planned_date, r.release_date) for r in (await db.execute(
        select(QARelease).where(QARelease.release_date.isnot(None)))).scalars().all()]

    def _release_for(w):
        for v, p, r in releases:
            if r and w["start"] <= r.date() <= w["end"]:
                return v
        return None

    made = {"requirements": 0, "test_cases": 0, "defects": 0, "uat": 0}
    for w in plan:
        code = w["code"]
        texts = [s for _d, s in w["commits"]]
        mods = Counter(_module(t) for t in texts) or Counter({"Cross-module": 1})
        top = [m for m, _n in mods.most_common(3) if m != "Cross-module"] or ["Cross-module"]
        label = f"{w['start'].strftime('%d %b')} – {w['end'].strftime('%d %b')}"
        rel = _release_for(w)
        title = (f"Week {code[-2:]} ({label}): {len(texts)} changes — {', '.join(top)}")[:200]
        lines = [f"Work delivered {label} {w['start'].year}"
                 + (f" (release {rel})" if rel else "") + ":"]
        lines += [f"• {d.strftime('%d %b')} — {s}" for d, s in w["commits"]]
        if w["tests"]:
            lines += ["", f"Automated tests added: {len(w['tests'])}"]
        if w["fixes"]:
            lines += [f"Bug fixes: {len(w['fixes'])} (see Defects BUG-{code}-…)"]
        desc = "\n".join(lines)
        status = RequirementStatus.in_progress if w["current"] else RequirementStatus.done
        created_at = datetime.combine(w["end"] if not w["current"] else w["start"], datetime.min.time()).replace(hour=18)
        rcode = f"REQ-{code}"
        req = reqs.get(rcode)
        if req is None:
            req = QARequirement(req_code=rcode, title=title, description=desc, module=top[0],
                                source=RequirementSource.change_req, priority=RequirementPriority.medium,
                                status=status, created_by=CREATED_BY, created_at=created_at, updated_at=now)
            db.add(req)
            await db.flush()
            reqs[rcode] = req
            made["requirements"] += 1
        elif req.created_by == CREATED_BY and (req.status != status or req.description != desc):
            # the week was still running last time — refresh it (never an edited one)
            req.title, req.description, req.module, req.status, req.updated_at = title, desc, top[0], status, now

        # UAT Analysis (2026-12-07, Pankaj): one business UAT scenario per week,
        # linked to the week's requirement, listing what users should check.
        # Created as Pending Execution — only a person marks it Pass / Fail.
        ucode = f"UAT-{code}"
        uat_title = (f"Week {code[-2:]} ({label}) business check — {', '.join(top)}")[:200]
        uat_scn = "\n".join([f"Check on production the changes delivered {label} {w['start'].year}"
                             + (f" (release {rel})" if rel else "") + ":"]
                            + [f"• {s}" for _d, s in w["commits"]])
        uat_acc = ("Each change works for the roles that use it, on desktop and phone; nothing that worked "
                   "before is broken; any problem is logged as a Defect against this week.")
        u = uats.get(ucode)
        if u is None:
            db.add(QAUATScenario(uat_code=ucode, requirement_id=req.id, title=uat_title, scenario=uat_scn,
                                 acceptance_criteria=uat_acc, business_owner="Pankaj Sehgal",
                                 status=UATStatus.pending, created_by=CREATED_BY, created_at=created_at))
            made["uat"] += 1
        elif u.created_by == CREATED_BY and u.status == UATStatus.pending and u.scenario != uat_scn:
            u.title, u.scenario = uat_title, uat_scn      # the week was still running — refresh it

        # Codes follow the order things were first seen, and an item already
        # recorded (by its test file / its text) is never added again (2026-12-13:
        # numbering by position made a same-day addition re-add an earlier row).
        for d, path, summ in w["tests"]:
            if f"pytest -q {path}" in tc_paths:
                continue
            n = 1
            while f"TC-{code}-{n:02d}" in tcs:
                n += 1
            tcode = f"TC-{code}-{n:02d}"
            tc_paths.add(f"pytest -q {path}")
            db.add(QATestCase(
                tc_code=tcode, requirement_id=req.id, title=_title_from_test(path, summ),
                scenario=(summ or "") + f"\nAutomated test: {path}",
                steps=f"pytest -q {path}", expected_result="All tests in the file pass.",
                type=TestCaseType.regression, status=TestCaseStatus.active, is_automated=True,
                module=_module(path + " " + (summ or "")), created_by=CREATED_BY,
                created_at=datetime.combine(d, datetime.min.time()).replace(hour=12), updated_at=now))
            tcs.add(tcode)
            made["test_cases"] += 1

        for d, text in w["fixes"]:
            if (code, text[:200]) in bug_titles:
                continue
            n = 1
            while f"BUG-{code}-{n:02d}" in bugs:
                n += 1
            bcode = f"BUG-{code}-{n:02d}"
            bug_titles.add((code, text[:200]))
            at = datetime.combine(d, datetime.min.time()).replace(hour=12)
            db.add(QADefect(
                defect_code=bcode, title=text[:200], description=text,
                severity=DefectSeverity.medium, priority=DefectPriority.p3, status=DefectStatus.closed,
                module=_module(text), environment="Production", build_version=rel,
                resolution="Fixed in this week's deploy (from the commit history).",
                reported_by=CREATED_BY, reported_at=at, resolved_at=at, closed_at=at))
            bugs.add(bcode)
            made["defects"] += 1
    await db.commit()
    return made


def is_fix(text: str) -> bool:
    """A change that fixes something (same rule as the weekly Defects)."""
    return bool(_FIX.search(text or ""))


async def dedupe_auto_qa(db) -> dict:
    """Remove repeats the old position-based numbering created (2026-12-13):
    a system-auto Defect with the same title in the same week, or a system-auto
    Test Case for the same test file. Keeps the lowest code; only rows this
    service made, never one a person added or ran. Audit-logged first."""
    from sqlalchemy import select
    from models.qa_uat import QADefect, QATestCase, QATestExecution
    from services.audit_engine import audit
    gone = {"defects": 0, "test_cases": 0}
    rows = (await db.execute(select(QADefect).where(QADefect.reported_by == CREATED_BY,
            QADefect.defect_code.like("BUG-____-W%")).order_by(QADefect.defect_code))).scalars().all()
    seen = set()
    for r in rows:
        k = (r.defect_code[4:12], r.title)
        if k in seen:
            await audit(db, "QA_AUTO_DEDUPE", None, "qa_defects", str(r.id)[:50],
                        old_value={"code": r.defect_code, "title": r.title}, notes="repeat of an earlier auto defect")
            await db.delete(r)
            gone["defects"] += 1
        else:
            seen.add(k)
    tcs = (await db.execute(select(QATestCase).where(QATestCase.created_by == CREATED_BY,
           QATestCase.tc_code.like("TC-____-W%")).order_by(QATestCase.tc_code))).scalars().all()
    ran = set((await db.execute(select(QATestExecution.test_case_id).where(
        QATestExecution.executed_by != CREATED_BY))).scalars().all())
    seen = set()
    for t in tcs:
        if t.steps in seen and t.id not in ran:
            for ex in (await db.execute(select(QATestExecution).where(QATestExecution.test_case_id == t.id))).scalars().all():
                await db.delete(ex)
            await audit(db, "QA_AUTO_DEDUPE", None, "qa_test_cases", str(t.id)[:50],
                        old_value={"code": t.tc_code, "steps": t.steps}, notes="repeat of an earlier auto test case")
            await db.delete(t)
            gone["test_cases"] += 1
        elif t.steps:
            seen.add(t.steps)
    if gone["defects"] or gone["test_cases"]:
        await db.commit()
    return gone


_REL_TITLE = re.compile(r"^(?P<head>.* batch — )(?P<n>\d+) changes \((?P<f>\d+) fixes\)$")


async def refresh_auto_release_titles(db) -> int:
    """System-auto releases say "N changes (M fixes)". M used to count only
    commits starting "fix:", so every release since September said "0 fixes"
    (2026-12-13). Recount M with the Defects rule over the release's dates."""
    from sqlalchemy import select
    from models.qa_uat import QARelease
    from routers.qa_uat import _get_recent_commits
    commits = _get_recent_commits()
    changed = 0
    for r in (await db.execute(select(QARelease).where(QARelease.created_by == "system-auto"))).scalars().all():
        m = _REL_TITLE.match(r.title or "")
        if not m or not r.planned_date or not r.release_date:
            continue
        a, b = r.planned_date.strftime("%Y-%m-%d"), r.release_date.strftime("%Y-%m-%d")
        items = [c for c in commits if a <= c["date"] <= b]
        if not items:
            continue
        fixes = sum(1 for c in items if c["category"] == "Bug Fix" or is_fix(c["msg"]))
        title = f"{m.group('head')}{m.group('n')} changes ({fixes} fixes)"
        if title != r.title:
            r.title = title
            changed += 1
    if changed:
        await db.commit()
    return changed


TEST_RESULTS = os.path.join(_ROOT, "qa_docs", "test_results.txt")


def test_run_summary():
    """The latest automated run from qa_docs/test_results.txt (written by
    _gen_qa_test_results.py): {"at": datetime, "commit", "passed", "failed",
    "skipped", "files": {path: (passed, failed, skipped)}} or None."""
    try:
        with open(TEST_RESULTS, encoding="utf-8") as fh:
            lines = [ln.rstrip("\n") for ln in fh if ln.strip()]
    except OSError:
        return None
    if not lines or not lines[0].startswith("#run|"):
        return None
    try:
        _t, at, sha, p, f, sk = lines[0].split("|")
        files = {}
        for ln in lines[1:]:
            path, a, b, c = ln.split("|")
            files[path] = (int(a), int(b), int(c))
        return {"at": datetime.strptime(at, "%Y-%m-%d %H:%M"), "commit": sha, "passed": int(p),
                "failed": int(f), "skipped": int(sk), "files": files}
    except ValueError:
        return None


async def record_test_results(db) -> int:
    """One Test Execution per automated Test Case for the latest run
    (2026-12-13): Pass when every test in the file passed, Fail when any
    failed, Skipped when all were skipped. Idempotent per run."""
    from sqlalchemy import select
    from models.qa_uat import ExecutionStatus, QARelease, QATestCase, QATestExecution
    run = test_run_summary()
    if not run:
        return 0
    tag = f"Automated run {run['at']:%Y-%m-%d %H:%M}" + (f" ({run['commit']})" if run["commit"] else "")
    done = set((await db.execute(select(QATestExecution.test_case_id).where(
        QATestExecution.notes == tag))).scalars().all())
    rel = (await db.execute(select(QARelease.version).where(QARelease.release_date.isnot(None))
           .order_by(QARelease.release_date.desc()).limit(1))).scalars().first()
    tcs = (await db.execute(select(QATestCase).where(QATestCase.is_automated == True,   # noqa: E712
           QATestCase.steps.like("pytest -q tests/%")))).scalars().all()
    made = 0
    for tc in tcs:
        path = tc.steps[len("pytest -q "):].strip()
        res = run["files"].get(path)
        if not res or tc.id in done:
            continue
        p, f, sk = res
        status = ExecutionStatus.fail if f else (ExecutionStatus.pass_ if p else ExecutionStatus.skipped)
        db.add(QATestExecution(test_case_id=tc.id, status=status,
                               actual_result=f"{p} passed, {f} failed, {sk} skipped",
                               notes=tag, build_version=rel, environment="Automated",
                               executed_by=CREATED_BY, executed_at=run["at"]))
        made += 1
    if made:
        await db.commit()
    return made

