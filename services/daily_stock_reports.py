"""Daily Report — the Daily Stock exports (Overall / Tag Based / Location Based)
generated automatically every day at 9:00 PM and kept as downloadable files.

Files live under uploads/daily_stock_reports/<YYYY-MM-DD>/{overall,tags,location}.csv
(uploads/ is the persistent bind mount in the Docker deployment, so reports
survive redeploys). No database table: the folder IS the index, which keeps
this out of the schema. A report is listed only when all three files exist.

The generated content is exactly what the Daily Stock page's own exports produce
for that date (routers.reports.build_*_csv), so it follows the same rules
(Opening / Closing = Opening + received - the day's sales, no sold / GRN rows, no
deactivated or trashed tags, sales by Sale Date).

The page offers the workbook (all three as sheets) and overall.csv; tags.csv and
location.csv are kept only to build that workbook (2026-12-22).

A 9 PM file is a snapshot. Once the day is over it is built again (finalize_due),
so tags received or sold after 9 PM are in it and Closing equals the next day's
Opening; back-dated entries made later still are not. The same step rebuilt the
files saved before 2026-12-22, whose Closing left out tags received that day; the
originals are kept in <day>/old_closing_rule/. Days before the feature
existed were generated afterwards from the Stage Movement log (see backfill).
"""
import logging
import asyncio
import os
import re
import shutil
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

from config import UPLOADS_DIR
from utils.timezone import app_now

REPORTS_DIR = Path(UPLOADS_DIR) / "daily_stock_reports"
KIND_FILES = {"overall": "overall.csv", "tags": "tags.csv", "location": "location.csv"}
FIRST_REPORT_DATE = date(2026, 9, 1)     # the Daily Report table starts here
GENERATE_AT_HOUR = 21                    # 9:00 PM app time
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CHECK_EVERY_SECONDS = 120
FINAL_MARK = "final.txt"                 # built after the day ended, with the current Closing rule
FINAL_RULE = "closing = opening + received - sold"
OLD_RULE_DIR = "old_closing_rule"
FINALIZE_PER_CHECK = 3                   # a few days per check, so the server stays free for users


def report_file(report_date: str, kind: str) -> Path | None:
    """Path of one saved file, or None if the date/kind is invalid or missing.
    Both inputs are validated against fixed patterns, so no path can escape REPORTS_DIR."""
    if not _DATE_RE.match(report_date or "") or kind not in KIND_FILES:
        return None
    path = REPORTS_DIR / report_date / KIND_FILES[kind]
    return path if path.is_file() else None


def _is_complete(day: date) -> bool:
    return all(report_file(day.isoformat(), k) for k in KIND_FILES)


def list_reports() -> list[dict]:
    """Every complete saved report, latest date first."""
    out = []
    if REPORTS_DIR.is_dir():
        for child in REPORTS_DIR.iterdir():
            if child.is_dir() and _DATE_RE.match(child.name) and _is_complete(date.fromisoformat(child.name)):
                d = date.fromisoformat(child.name)
                out.append({"date": child.name, "label": d.strftime("%d-%b-%Y")})
    out.sort(key=lambda r: r["date"], reverse=True)
    return out


def _write_atomic(path: Path, text: str) -> None:
    """Write via a temp file in the same folder, then rename into place, so a
    half-written file is never listed or downloaded."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    os.replace(tmp, path)        # a failed write leaves only an ignored *.tmp behind


async def generate_report(db, day: date) -> None:
    """Build and save all three files for `day` (replaces any existing ones)."""
    from routers.reports import build_overall_csv, build_tags_csv, build_location_csv
    builders = {"overall": build_overall_csv, "tags": build_tags_csv, "location": build_location_csv}
    for kind, build in builders.items():
        text = await build(db, day, False, [])
        _write_atomic(REPORTS_DIR / day.isoformat() / KIND_FILES[kind], text)


def days_due(now: datetime) -> list[date]:
    """Dates whose report should exist right now: today once it is 9 PM, and the
    last two days as catch-up (the server was down at 9 PM, or a run failed)."""
    today = now.date()
    due = [today] if now.hour >= GENERATE_AT_HOUR else []
    due += [today - timedelta(days=1), today - timedelta(days=2)]
    return [d for d in due if d >= FIRST_REPORT_DATE]


async def generate_missing(now: datetime | None = None) -> list[str]:
    """Generate every due report that is not saved yet. Returns the dates done."""
    from database import AsyncSessionLocal
    done = []
    for day in days_due(now or app_now()):
        if _is_complete(day):
            continue
        try:
            async with AsyncSessionLocal() as db:
                await generate_report(db, day)
            done.append(day.isoformat())
            logging.getLogger(__name__).info(f"  [DailyReport] generated {day.isoformat()}")
        except Exception as exc:               # noqa: BLE001 — retried on the next check
            logging.getLogger(__name__).warning(f"  [DailyReport] {day.isoformat()} failed (will retry): {exc}")
    return done


def _is_final(day: date) -> bool:
    return (REPORTS_DIR / day.isoformat() / FINAL_MARK).is_file()


async def finalize_due(now: datetime | None = None, limit: int = FINALIZE_PER_CHECK) -> list[str]:
    """Rebuild saved reports of finished days that are not final yet, newest
    first, at most `limit` per call. Files from before the 2026-12-22 Closing rule
    (no mark in the folder at all) are copied to OLD_RULE_DIR first."""
    from database import AsyncSessionLocal
    from routers.reports import _SNAP_CACHE
    today = (now or app_now()).date()
    todo = [d for d in (date.fromisoformat(r["date"]) for r in list_reports())
            if d < today and not _is_final(d)][:limit]
    done = []
    for day in todo:
        folder = REPORTS_DIR / day.isoformat()
        try:
            if day < date(2026, 12, 22):
                keep = folder / OLD_RULE_DIR
                keep.mkdir(exist_ok=True)
                for name in KIND_FILES.values():
                    if not (keep / name).exists():      # never overwrite the original with a rebuilt one
                        tmp = keep / (name + ".tmp")
                        shutil.copy2(folder / name, tmp)
                        os.replace(tmp, keep / name)
            _SNAP_CACHE.clear()                         # not a snapshot from before midnight
            async with AsyncSessionLocal() as db:
                await generate_report(db, day)
            _write_atomic(folder / FINAL_MARK, FINAL_RULE + "\n")
            done.append(day.isoformat())
            logging.getLogger(__name__).info(f"  [DailyReport] finalized {day.isoformat()}")
        except Exception as exc:               # noqa: BLE001 — retried on the next check
            logging.getLogger(__name__).warning(f"  [DailyReport] finalize {day.isoformat()} failed (will retry): {exc}")
        finally:
            _SNAP_CACHE.clear()                         # a day's tag list is large: don't pile them up
    return done


async def scheduler_loop() -> None:
    """Started once from main.py's startup. Checks every couple of minutes; the
    app runs a single uvicorn worker, and generation skips anything already saved,
    so an overlap could only ever repeat work, never duplicate a report."""
    await asyncio.sleep(30)                    # let startup finish first
    while True:
        try:
            # Same rule as the pages (2026-11-27): no ETP / trashed / inactive tags.
            from utils.hidden_tags import hidden_tags_scope
            with hidden_tags_scope():
                await generate_missing()
                await finalize_due()
        except Exception as exc:               # noqa: BLE001
            logging.getLogger(__name__).warning(f"  [DailyReport] scheduler error: {exc}")
        await asyncio.sleep(_CHECK_EVERY_SECONDS)


async def backfill(start: date | None = None, end: date | None = None, force: bool = False) -> list[str]:
    """One-off: generate reports for past days (default FIRST_REPORT_DATE .. yesterday)
    from the Stage Movement log. Skips days already saved unless force=True."""
    from database import AsyncSessionLocal
    start = start or FIRST_REPORT_DATE
    end = end or (app_now().date() - timedelta(days=1))
    done, day = [], start
    while day <= end:
        if force or not _is_complete(day):
            async with AsyncSessionLocal() as db:
                await generate_report(db, day)
            done.append(day.isoformat())
            logging.getLogger(__name__).info(f"  [DailyReport] backfilled {day.isoformat()}")
        day += timedelta(days=1)
    return done
