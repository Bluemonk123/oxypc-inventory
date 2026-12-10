"""Dealer Leads (2026-12-09, Pankaj — approved schema change).

One dealer can have several leads. Each Telecalling quotation belongs to one
lead: "New lead" when the quotation is created makes a new one, "Existing
lead" adds it to an open lead of the same dealer.

Lead ID: LD-TELE-<MMYYYY><NNNN> (NNNN restarts every month, server-made).
A lead is open until it is won (a quotation's payment is done) or lost (its
latest quotation is Rejected / Expired); that is worked out from the
quotations, so there is no status column. Lead Owner = the dealer's
assigned user (dealers.assigned_to), read live.
"""
import uuid
from utils.timezone import app_now
from sqlalchemy import Column, String, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from database import Base

LEAD_BASE = "LD-TELE"


class DealerLead(Base):
    __tablename__ = "dealer_leads"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lead_number = Column(String(30), unique=True, nullable=False, index=True)   # LD-TELE-MMYYYYNNNN
    dealer_id = Column(UUID(as_uuid=True), ForeignKey("dealers.id"), nullable=False, index=True)
    created_by = Column(String(50), nullable=True)
    created_at = Column(DateTime, default=app_now)


def lead_state(quotes) -> str:
    """'won' / 'lost' / 'open' from a lead's quotations (any order)."""
    if not quotes:
        return "open"
    # Closed / Won (2026-12-11, Pankaj): payment is recorded first, then the quotation
    # is approved on the Telecaller Board — the lead closes once a paid quotation is approved.
    if any((q.payment_status or "") == "done" and q.status == "approved" for q in quotes):
        return "won"
    latest = max(quotes, key=lambda q: q.created_at or app_now())
    return "lost" if latest.status in ("rejected", "expired") else "open"
