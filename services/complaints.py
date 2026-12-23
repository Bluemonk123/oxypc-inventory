"""Complaints on a tag (2026-12-23, Pankaj): the top bar's Complaint button.

Each complaint is a Notes History row (note type "Complaint", category = the
reason, text = the notes, stage = where the tag was). The tag moves to TRC
Production and keeps its location. The "Complaint" badge shows under the Tag
Number until the tag is back at Ready to Sale (or Sold)."""
from html import escape

from sqlalchemy import exists, select

from models.device import DeviceStage, StageMovement
from models.notes_history import NotesHistory

NOTE_TYPE = "Complaint"
_CLOSED_BY = (DeviceStage.ready_to_sale, DeviceStage.sold)


async def open_complaints(db, device_ids) -> dict:
    """{str(device id): latest open complaint} (reason, notes, by, at)."""
    ids, out = [d for d in {str(i) for i in device_ids or [] if i}], {}
    for i in range(0, len(ids), 5000):
        for n in (await db.execute(
                select(NotesHistory.device_id, NotesHistory.category, NotesHistory.note_text,
                       NotesHistory.written_by, NotesHistory.written_at)
                .where(NotesHistory.device_id.in_(ids[i:i + 5000]), NotesHistory.note_type == NOTE_TYPE,
                       ~exists().where(StageMovement.device_id == NotesHistory.device_id,
                                       StageMovement.to_stage.in_(_CLOSED_BY),
                                       StageMovement.moved_at > NotesHistory.written_at))
                .order_by(NotesHistory.written_at))).all():
            out[str(n.device_id)] = {"reason": n.category or "—", "notes": n.note_text, "by": n.written_by, "at": n.written_at}
    return out


def complaint_badge_html(c) -> str:
    tip = escape(f"{c['reason']}: {c['notes']}\nBy {c['by']}, {c['at']:%d-%m-%Y %H:%M}")
    return ('<br><span class="text-nowrap"><span class="badge rounded-pill tag-pill bg-warning-subtle text-warning-emphasis">Complaint</span>'
            f'<i class="bi bi-info-circle text-warning-emphasis ms-1" style="cursor:help" title="{tip}"></i></span>')


async def add_complaint_badges(db, badges: dict, device_ids) -> dict:
    """Puts the badge after a page's Tag Number icons (services/parts_changed)."""
    for did, c in (await open_complaints(db, device_ids)).items():
        badges[did] = badges.get(did, "") + complaint_badge_html(c)
    return badges
