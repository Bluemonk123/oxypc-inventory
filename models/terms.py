"""Terms & Conditions — reusable long-form policies (payment / delivery /
disclaimer). Managed in the admin 'Terms and Condition' page and embedded into
generated Purchase Order documents."""
import uuid
from utils.timezone import app_now
from sqlalchemy import Column, String, Text, Boolean, Integer, DateTime
from sqlalchemy.dialects.postgresql import UUID
from database import Base

# (value, label) — the three policy buckets
TERM_TYPES = [
    ("payment",    "Payment Terms"),
    ("delivery",   "Delivery Terms"),
    ("disclaimer", "Disclaimer"),
]
TERM_TYPE_LABELS = dict(TERM_TYPES)

# Policy per document (2026-12-10, Pankaj): one policy per document type, kept
# in term_type. When it is Active, the printed document gets an extra page with
# the policy's title and content. payment / delivery / disclaimer above are the
# older reusable policies (no longer printed on any document).
DOC_POLICY_TYPES = [
    ("tax_invoice",        "Tax Invoice",                   "Sales"),
    ("sale_challan",       "Sale - Delivery Challan",       "Sales"),
    ("rental_invoice",     "Rental Invoice",                "Rentals"),
    ("rental_challan",     "Rental - Delivery Challan",     "Rentals"),
    ("returnable_summary", "Returnable Summary",            "Returnables"),
    ("returnable_challan", "Returnable - Delivery Challan", "Returnables"),
    ("crm_quote",          "Quotation (Procurement)",       "CRM"),
    ("dealer_quote",       "Quotation (Telecaller)",        "Telecaller"),
    ("purchase_order",     "Purchase Order",                "CRM"),
    ("sales_order",        "Sales Order",                   "CRM"),
]
DOC_POLICY_LABELS = {k: v for k, v, _ in DOC_POLICY_TYPES}


class TermsCondition(Base):
    __tablename__ = "terms_conditions"

    id            = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    term_type     = Column(String(20),  nullable=False, index=True)  # payment/delivery/disclaimer
    title         = Column(String(200), nullable=False)
    content       = Column(Text,        nullable=False)
    is_active     = Column(Boolean,     default=True, nullable=False)
    display_order = Column(Integer,     default=0)
    created_by    = Column(String(50),  nullable=True)
    created_at    = Column(DateTime,    default=app_now)
    updated_at    = Column(DateTime,    default=app_now, onupdate=app_now)
