"""Append "Update — <date>" pages to the SRS handbook PDFs (2026-12-13).

    python3 qa_docs/handbook_updates/build.py      (needs playwright + pypdf)

For each document in content.DOCS: render its update pages (HTML → PDF with
Chromium, A4, same colours as the handbook), then write the document again
as the original pages followed by the update pages. The original PDFs were
made without a source in this repository, so updates are added this way
rather than by editing their pages.

* 01–06 keep their file names (qa_docs/handbook/0N_*.pdf).
* The Design System becomes a new file 07_Design_System_v2.8.pdf (v2.7 stays).
* 00_OxyPC_Handbook_All_Documents.pdf is rebuilt: its first two pages
  (cover + contents) and then the seven updated documents.
Run it once per update: it always starts from the 6 Nov originals, read
from git (BASE_COMMIT), so running it twice never adds the pages twice and
the repository holds no second copy of the PDFs.
"""
from __future__ import annotations

import html
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
HB = os.path.join(os.path.dirname(HERE), "handbook")
BASE_COMMIT = "aebe6ba"   # last commit with the 6 Nov handbook PDFs
sys.path.insert(0, HERE)
from content import AS_OF, DOCS, SINCE  # noqa: E402

FILES = {
    "01": "01_Product_Overview.pdf",
    "02": "02_Business_Requirements_BRD.pdf",
    "03": "03_Personas_and_Journeys.pdf",
    "04": "04_Permission_and_Security_Rules.pdf",
    "05": "05_Technical_Architecture.pdf",
    "06": "06_UAT_and_Disaster_Recovery.pdf",
    "07": "07_Design_System_v2.7.pdf",
}
OUT_NAME = dict(FILES, **{"07": "07_Design_System_v2.8.pdf"})
COMBINED = "00_OxyPC_Handbook_All_Documents.pdf"

CSS = """
@page { size: A4; margin: 18mm 16mm 20mm 16mm; }
* { box-sizing: border-box; }
body { font-family: Inter, Arial, sans-serif; color: #17202b; font-size: 9.6pt; line-height: 1.45; margin: 0; }
.pill { display: inline-block; background: #0e3a7a; color: #fff; font-weight: 600; font-size: 7.5pt;
        letter-spacing: .08em; padding: 3px 9px; border-radius: 99px; text-transform: uppercase; }
h1 { color: #0e3a7a; font-size: 22pt; line-height: 1.1; margin: 10px 0 4px; }
.sub { color: #5b6878; margin: 0 0 14px; }
h2 { color: #0e3a7a; font-size: 13pt; margin: 18px 0 6px; padding-bottom: 3px; border-bottom: 2px solid #0e3a7a; }
p { margin: 4px 0 8px; }
ul { margin: 4px 0 10px; padding-left: 16px; }
li { margin: 0 0 4px; }
table { width: 100%; border-collapse: collapse; margin: 6px 0 12px; font-size: 8.6pt; page-break-inside: auto; }
tr { page-break-inside: avoid; }
th { background: #0e3a7a; color: #fff; text-align: left; font-weight: 600; padding: 5px 6px; }
td { border-bottom: 1px solid #dfe5ec; padding: 5px 6px; vertical-align: top; }
td:first-child { font-weight: 600; white-space: nowrap; }
.band { height: 5px; background: linear-gradient(90deg, #0e3a7a 0 25%, #2e7d32 25% 50%, #f59e0b 50% 75%, #c2410c 75%); border-radius: 3px; margin: 2px 0 12px; }
"""


def _esc(t):
    return html.escape(str(t))


def page_html(doc, test_line):
    out = [f"<!DOCTYPE html><html><head><meta charset='utf-8'><style>{CSS}</style></head><body>",
           f"<span class='pill'>Update · {AS_OF}</span>",
           f"<h1>{_esc(doc['title'])} — what changed</h1>",
           f"<p class='sub'>Changes between the {SINCE} edition and {AS_OF}, checked against the code. "
           "The pages before this section are unchanged; where they differ, these pages win.</p>",
           "<div class='band'></div>"]
    for heading, intro, items in doc["sections"]:
        out.append(f"<h2>{_esc(heading)}</h2>")
        if intro:
            out.append(f"<p>{_esc(intro)}</p>")
        if isinstance(items, dict):
            out.append("<table><thead><tr>" + "".join(f"<th>{_esc(c)}</th>" for c in items["cols"]) + "</tr></thead><tbody>")
            for r in items["rows"]:
                out.append("<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in r) + "</tr>")
            out.append("</tbody></table>")
        else:
            out.append("<ul>" + "".join(f"<li>{_esc(test_line if i == 'TEST_RUN_LINE' else i)}</li>" for i in items) + "</ul>")
    out.append("</body></html>")
    return "".join(out)


def test_line():
    p = os.path.join(os.path.dirname(HERE), "test_results.txt")
    try:
        head = open(p, encoding="utf-8").readline().strip().split("|")
        _t, at, _sha, ok, bad, sk = head
        files = sum(1 for _ in open(p, encoding="utf-8")) - 1
        return (f"Automated tests: the full suite was run on {at[:10]} ({files} test files, {int(ok) + int(bad):,} tests): "
                f"{int(ok):,} passed, {int(bad):,} failed, {int(sk):,} skipped. Each test file is a Test Case on "
                "Product Management › Test Cases with its latest result; failures are listed there to be fixed or retired.")
    except Exception:
        return ("Automated tests: each test file is a Test Case on Product Management › Test Cases; the results of a "
                "full run (python _gen_qa_test_results.py after pytest) are recorded there with each deploy.")


def main():
    from playwright.sync_api import sync_playwright
    from pypdf import PdfReader, PdfWriter

    base = tempfile.mkdtemp()
    repo = os.path.dirname(os.path.dirname(HERE))
    for f in list(FILES.values()) + [COMBINED]:
        data = subprocess.run(["git", "show", f"{BASE_COMMIT}:qa_docs/handbook/{f}"], cwd=repo,
                              capture_output=True, check=True).stdout
        open(os.path.join(base, f), "wb").write(data)
    tl = test_line()
    pages = {}
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        pg = b.new_page()
        for key, doc in DOCS.items():
            pg.set_content(page_html(doc, tl), wait_until="load")
            foot = (f"<div style='font-family:Inter,Arial;font-size:7pt;color:#6c757d;width:100%;padding:0 16mm;display:flex'>"
                    f"<span>Inventory Lifecycle · {_esc(doc['title'])} · Update {AS_OF}</span>"
                    "<span style='margin-left:auto'><span class='pageNumber'></span> / <span class='totalPages'></span></span></div>")
            path = os.path.join(base, f"update_{key}.pdf")
            pg.pdf(path=path, format="A4", print_background=True, display_header_footer=True,
                   header_template="<div></div>", footer_template=foot, prefer_css_page_size=True)
            pages[key] = path
        b.close()

    counts = {}
    for key, fname in FILES.items():
        w = PdfWriter()
        for src in (os.path.join(base, fname), pages[key]):
            for p in PdfReader(src).pages:
                w.add_page(p)
        out = os.path.join(HB, OUT_NAME[key])
        with open(out, "wb") as fh:
            w.write(fh)
        counts[key] = len(PdfReader(out).pages)
    w = PdfWriter()
    base_comb = PdfReader(os.path.join(base, COMBINED))
    for i in range(2):                       # cover + contents of the combined handbook
        w.add_page(base_comb.pages[i])
    for key in FILES:
        for p in PdfReader(os.path.join(HB, OUT_NAME[key])).pages:
            w.add_page(p)
    with open(os.path.join(HB, COMBINED), "wb") as fh:
        w.write(fh)
    counts["00"] = len(PdfReader(os.path.join(HB, COMBINED)).pages)
    print("pages:", counts)
    return counts


if __name__ == "__main__":
    main()
