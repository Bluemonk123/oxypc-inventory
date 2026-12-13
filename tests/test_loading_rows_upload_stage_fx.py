"""Loading rows, upload progress and stage-change rows (2026-12-13, Pankaj).

* Global Table: a table whose rows arrive after the page opens (ajax /
  serverSide, or data: [] with loadingRows: true) shows shimmer rows until
  they do — never left on after a page that writes its rows in.
* A form that sends a CSV / Excel file shows a progress panel (file, rows,
  size, bar) until the result page opens; the result counts count up.
* Change Stage: rows on screen flip to the new stage and refresh in place;
  a row that leaves the page slides out (window.gtStageChanged), instead of
  an alert and a full page reload — pages that can't refresh still reload."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
GT = (ROOT / "static/js/global-table.js").read_text(encoding="utf-8")
MO = (ROOT / "static/js/motion.js").read_text(encoding="utf-8")
CSS = (ROOT / "static/css/app.css").read_text(encoding="utf-8")


def test_loading_rows_only_for_tables_that_fetch():
    block = GT.split("(function gtLoadingRows()", 1)[1][:2500]
    assert "merged.serverSide || merged.ajax" in block
    assert "opts.loadingRows === true && Array.isArray(dtOptions.data)" in block   # data: [] opts in
    assert "setTimeout(function () { if (loading) { stop(); dt.draw(false); } }, 8000)" in block
    assert ".gt-sk" in CSS and "tr.gt-skel" in CSS
    assert ".dataTables_wrapper:has(tr.gt-skel) .dataTables_processing { display: none !important; }" in CSS


def test_upload_progress_panel_for_csv_and_excel_forms():
    assert "function uploadProgress(form, btn)" in MO and "uploadProgress(form, btn);" in MO
    fn = MO.split("function uploadProgress(form, btn)", 1)[1][:3000]
    assert "csv|xlsx|xls|txt" in fn and "Checking " in fn and "Uploading…" in fn
    assert ".oxy-up" in (ROOT / "static/css/motion.css").read_text(encoding="utf-8")
    res = (ROOT / "templates/bulk_upload/result.html").read_text(encoding="utf-8")
    assert res.count('class="oxy-count-up"') == 2 and ".oxy-count-up" in MO


def test_stage_change_flips_and_slides_rows():
    assert "window.gtStageChanged = function (changes)" in GT
    assert "dt.on('xhr.dt.gtfx'" in GT and "dt.on('preDraw.dt.gtfx'" in GT
    assert "$.fn.dataTable.ext.internal._fnDraw(settings, true)" in GT
    assert ".gt-flip" in CSS and "tr.gt-leave" in CSS
    modal = (ROOT / "templates/_change_stage_modal.html").read_text(encoding="utf-8")
    assert "window.gtStageChanged(changes)" in modal
    assert "window.location.reload();" in modal                     # pages that can't refresh in place
