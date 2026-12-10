import uuid
from utils.timezone import app_now
from sqlalchemy import Date, Column, String, DateTime, ForeignKey, Text, Numeric, Integer, Boolean
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from database import Base
from models.dealer_lead import DealerLead  # noqa: F401  (relationship target)


class DealerQuotation(Base):
    """Quotation shared with a dealer — snapshots dealer + company details at
    creation time so the document stays accurate even if the Dealer record or
    Company Settings change later."""
    __tablename__ = "dealer_quotations"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    quote_number = Column(String(30), unique=True, nullable=False, index=True)  # QTN-0001
    dealer_id = Column(UUID(as_uuid=True), ForeignKey("dealers.id"), nullable=False, index=True)

    # Dealer snapshot (for the "Quotation Shared" table + document header)
    customer_name = Column(String(200), nullable=False)
    customer_type = Column(String(30), nullable=True)
    dealer_phone = Column(String(20), nullable=True)
    dealer_email = Column(String(100), nullable=True)
    dealer_address = Column(Text, nullable=True)
    dealer_gstin = Column(String(20), nullable=True)

    # Company snapshot (from Company Settings at creation time)
    company_name = Column(String(200), nullable=True)
    company_address = Column(Text, nullable=True)
    company_gstin = Column(String(20), nullable=True)
    company_phone = Column(String(20), nullable=True)
    company_email = Column(String(100), nullable=True)

    payment_terms = Column(Text, nullable=True)
    additional_notes = Column(Text, nullable=True)
    # Create Quotation header (2026-11-16, Pankaj — approved schema change)
    quote_date = Column(Date, nullable=True)
    contact_type = Column(String(30), nullable=True)
    special_conditions = Column(Text, nullable=True)
    expected_close_date = Column(Date, nullable=True)   # Expected Close Date (2026-12-08, Pankaj — approved schema change)
    # Lead (2026-12-09, Pankaj — approved schema change): models/dealer_lead.py
    lead_id = Column(UUID(as_uuid=True), ForeignKey("dealer_leads.id"), nullable=True, index=True)
    # Payments (2026-12-08, Pankaj — approved schema change): "Verify Payment" on an
    # Approved quotation sends it to the Payments card (status pending); the Add /
    # Verify pop-up records the Invoice/UTR number + payment date (status done).
    payment_status       = Column(String(20), nullable=True)    # None / pending / done
    payment_requested_by = Column(String(50), nullable=True)
    payment_requested_at = Column(DateTime, nullable=True)
    payment_ref          = Column(String(100), nullable=True)   # Invoice / UTR number
    # Ship To (2026-12-10, Pankaj): False / NULL = same as the customer (Bill To)
    # address; True = the separate shipping address below, printed under Ship To
    # (and on a Sales Order made from this quotation).
    ship_to_different    = Column(Boolean, nullable=True, default=False)
    ship_address         = Column(Text, nullable=True)
    ship_city            = Column(String(100), nullable=True)
    ship_state           = Column(String(100), nullable=True)
    payment_date         = Column(Date, nullable=True)
    payment_verified_by  = Column(String(50), nullable=True)
    payment_verified_at  = Column(DateTime, nullable=True)

    total_quantity = Column(Integer, nullable=False, default=0)
    total_price = Column(Numeric(14, 2), nullable=False, default=0)

    status = Column(String(20), nullable=False, default="added")  # added / negotiation / approved / rejected / expired (2026-11-10; was shared / confirmed)
    created_by = Column(String(50), nullable=True)
    created_at = Column(DateTime, default=app_now)
    confirmed_by = Column(String(50), nullable=True)
    confirmed_at = Column(DateTime, nullable=True)

    dealer = relationship("Dealer")
    lead = relationship("DealerLead", lazy="joined")   # joined: read in templates without an extra await
    items = relationship("DealerQuotationItem", back_populates="quotation",
                          cascade="all, delete-orphan", order_by="DealerQuotationItem.sort_order")


class DealerQuotationItem(Base):
    __tablename__ = "dealer_quotation_items"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    quotation_id = Column(UUID(as_uuid=True), ForeignKey("dealer_quotations.id"), nullable=False, index=True)
    po_category = Column(String(100), nullable=True)  # from master_options('po_category')
    product_name = Column(String(200), nullable=False)
    model_name = Column(String(200), nullable=True)
    quantity = Column(Integer, nullable=False, default=1)
    unit_price = Column(Numeric(12, 2), nullable=False, default=0)
    total_price = Column(Numeric(14, 2), nullable=False, default=0)
    sort_order = Column(Integer, default=0)
    # Line specs (2026-11-16, Pankaj — approved schema change), same as CRM quote lines
    device_category = Column(String(50), nullable=True)
    make = Column(String(100), nullable=True)
    cpu = Column(String(100), nullable=True)
    cpu_gen = Column(String(50), nullable=True)
    ram = Column(String(30), nullable=True)
    storage = Column(String(30), nullable=True)
    grade = Column(String(20), nullable=True)

    quotation = relationship("DealerQuotation", back_populates="items")
