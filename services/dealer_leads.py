"""Dealer Leads helpers (2026-12-09, Pankaj). See models/dealer_lead.py."""
from datetime import date

from sqlalchemy import select, text

from models.dealer_lead import DealerLead, LEAD_BASE, lead_state
from utils.quote_numbers import next_monthly_number


async def next_lead_number(db, on: date | None = None) -> str:
    """LD-TELE-<MMYYYY><NNNN>; NNNN restarts every month."""
    return await next_monthly_number(db, DealerLead.lead_number, LEAD_BASE, on)


async def open_leads(db, dealer_id) -> list[DealerLead]:
    """The dealer's leads that are still open (not won / lost), newest first."""
    from models.dealer_quotation import DealerQuotation
    leads = (await db.execute(select(DealerLead).where(DealerLead.dealer_id == dealer_id)
                              .order_by(DealerLead.created_at.desc()))).scalars().all()
    if not leads:
        return []
    quotes = (await db.execute(select(DealerQuotation).where(
        DealerQuotation.lead_id.in_([l.id for l in leads])))).scalars().all()
    by = {}
    for q in quotes:
        by.setdefault(q.lead_id, []).append(q)
    return [l for l in leads if lead_state(by.get(l.id, [])) == "open"]


async def backfill_leads(sess) -> int:
    """Existing quotations made before leads existed each get their own lead
    (approved 2026-12-09). Idempotent: only rows with no lead; skipped while
    the table / column are not there yet."""
    ok = (await sess.execute(text(
        "SELECT to_regclass('public.dealer_leads') IS NOT NULL AND EXISTS ("
        "SELECT 1 FROM information_schema.columns WHERE table_name = 'dealer_quotations' AND column_name = 'lead_id')"))).scalar()
    if not ok:
        return 0
    rows = (await sess.execute(text(
        "SELECT id, dealer_id, created_by, COALESCE(created_at, LOCALTIMESTAMP) AS c FROM dealer_quotations "
        "WHERE lead_id IS NULL ORDER BY created_at, quote_number"))).all()
    for qid, dealer_id, created_by, created_at in rows:
        num = await next_lead_number(sess, created_at.date())
        lead = DealerLead(lead_number=num, dealer_id=dealer_id, created_by=created_by, created_at=created_at)
        sess.add(lead)
        await sess.flush()
        await sess.execute(text("UPDATE dealer_quotations SET lead_id = :l WHERE id = :q"), {"l": lead.id, "q": qid})
    if rows:
        await sess.execute(text(
            "INSERT INTO audit_logs (id, username, action, table_name, record_id, notes, timestamp) "
            "VALUES (gen_random_uuid(), 'system', 'DEALER_LEADS_BACKFILLED', 'dealer_leads', :r, :n, now())"),
            {"r": f"bulk:{len(rows)}", "n": f"One lead created for each of {len(rows)} existing quotations"})
    await sess.commit()
    return len(rows)
