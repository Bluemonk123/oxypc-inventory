"""Write qa_docs/test_results.txt from pytest JUnit XML reports (2026-12-13).

    python -m pytest tests --junitxml=/tmp/junit.xml
    python _gen_qa_test_results.py /tmp/junit.xml [more.xml ...]

One line per test file:  path|passed|failed|skipped
First line (header):     #run|YYYY-MM-DD HH:MM|commit|tests passed|failed|skipped

At startup services/qa_weekly.record_test_results() turns each line into a
Test Execution on that file's automated Test Case (Product Management › Test
Cases: Last Run / Result; Dashboard Pass Rate; RTM coverage). Production has
no tests or .git, so the results travel with the code like changelog.txt.
Several reports (e.g. one per test file) are merged.
"""
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "qa_docs", "test_results.txt")


def main(xml_paths):
    files = defaultdict(lambda: [0, 0, 0])   # passed, failed, skipped
    cases = [tc for x in xml_paths for tc in ET.parse(x).iter("testcase")]
    for tc in cases:
        cls = tc.get("classname") or ""
        if not cls and (tc.get("name") or "").startswith("tests."):
            cls = tc.get("name")            # a file that could not be collected
        if not cls.startswith("tests."):
            continue
        path = "tests/" + cls.split(".")[1] + ".py"
        if any(ch.tag in ("failure", "error") for ch in tc):
            files[path][1] += 1
        elif any(ch.tag == "skipped" for ch in tc):
            files[path][2] += 1
        else:
            files[path][0] += 1
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                             capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:
        sha = ""
    when = datetime.fromtimestamp(max(os.path.getmtime(x) for x in xml_paths)).strftime("%Y-%m-%d %H:%M")
    tp, tf, ts = (sum(v[i] for v in files.values()) for i in range(3))
    lines = [f"#run|{when}|{sha}|{tp}|{tf}|{ts}"]
    lines += [f"{p}|{v[0]}|{v[1]}|{v[2]}" for p, v in sorted(files.items())]
    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print(f"{OUT}: {len(files)} files — {tp} passed, {tf} failed, {ts} skipped")


if __name__ == "__main__":
    main(sys.argv[1:] or ["/tmp/junit.xml"])
