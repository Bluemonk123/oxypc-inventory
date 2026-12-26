"""
CRM Module Models — OxyPC Inventory
Tables: crm_contacts, crm_sourcing_deals, crm_sales_opportunities,
        crm_quotes, crm_quote_items, crm_activities
"""
import uuid
from datetime import datetime, date
from utils.timezone import app_now
from sqlalchemy import (
    Column, String, DateTime, Numeric, Integer, Text, Boolean, ForeignKey, Date,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from database import Base


# ── SOURCE TYPES (suppliers we buy from) ─────────────────────────────────────
SOURCE_TYPES = [
    ("recycler",  "Recycler"),
    ("refurb",    "Refurbisher"),
    ("endcust",   "Corporate Supplier"),
    ("trader",    "Trader / Broker"),
    ("indiv",     "Individual"),
    ("online",    "Online Source"),
]

# ── BUYER TYPES (who we sell to) ─────────────────────────────────────────────
BUYER_TYPES = [
    ("corp_buyer",    "Corporate Buyer"),
    ("dealer",        "Dealer"),
    ("online_seller", "Online Seller"),
    ("export",        "Export Trader"),
    ("retail",        "Retail Customer"),
    ("gov",           "Government / NGO"),
]

# ── SOURCING DEAL STAGES ──────────────────────────────────────────────────────
# Reworked 2026-10-27 (old keys quoted / agreed / po_raised are mapped once at
# startup by main._migrate_sourcing_stages_once: quoted -> quote,
# agreed -> negotiation, po_raised -> purchase_order).
# 2026-11-10 (Pankaj): "Lead Identified" -> "Lead Generated"; new "Pricing
# Added" (2nd) and "Pricing Approval" (Level 1, before Quote). A Negotiation
# Level 1 rejection sends the deal back to Pricing Approval.
SOURCING_STAGES = [
    ("lead",           "Lead Generated"),
    ("pricing",        "Pricing Added"),
    ("contacted",      "Contacted"),
    ("inspection",     "Inspection"),
    ("pricing_approval", "Pricing Approval"),
    ("quote",          "Quote"),
    ("negotiation",    "Negotiations"),
    ("purchase_order", "Purchase Order"),
    # Won / Lost decided before Payment; Closed is the final stage (2026-12-08, Pankaj).
    # Mark WON moves the deal straight on to Payment; Mark LOST ends it at Lost.
    ("won",            "Won"),
    ("lost",           "Lost"),
    ("payment",        "Payment"),
    ("received",       "Stock Received"),
    ("closed",         "Closed"),
]

# Items shown under each stage in Stage Progress, stored per deal in
# crm_sourcing_steps (one row per deal + step_key).
#   kind "user"     — assign a user (user icon opens the Assign modal)
#   kind "approval" — assign an approver, who then Approves / Rejects
#   kind "file"     — attach a document (shown on the right)
# Purchase Order's document is the latest PO generated from the deal — shown
# automatically, nothing to attach.
SOURCING_STAGE_STEPS = {
    "pricing_approval": [
        ("pricing_l1", "Level 1", "approval"),
    ],
    "inspection": [
        ("inspection_assign", "Assign to Inspection", "user"),
        ("inspection_report", "Inspection Report", "file"),
    ],
    "quote": [
        ("quote_l1", "Level 1", "approval"),
        ("quote_l2", "Level 2", "approval"),
        ("quote_file", "Quote", "file"),
    ],
    "negotiation": [
        ("negotiation_l1", "Level 1", "approval"),
        ("negotiation_quote", "Updated Quote", "file"),
    ],
    "purchase_order": [
        ("po_l1", "Level 1", "approval"),
        # Level 2 removed (2026-11-11, Pankaj): Level 1 only
    ],
    "payment": [
        ("payment_l1", "Level 1", "approval"),
        ("payment_invoice", "Invoice", "file"),
    ],
    "received": [
        ("received_assign", "Assign to Inventory", "user"),
    ],
    # Documents card on the deal page (2026-11-11, Pankaj): not a stage — the
    # other documents there reuse the stage files (Inspection Report, Quote, Invoice)
    "documents": [
        ("doc_purchase_order", "Purchase Order", "file"),
        ("doc_product_data_sheet", "Product Data Sheet", "file"),
    ],
}
SOURCING_STEP_INDEX = {key: (stage, label, kind)
                       for stage, steps in SOURCING_STAGE_STEPS.items()
                       for key, label, kind in steps}

# ── SALES OPPORTUNITY (BUYER DEAL) STAGES ──────────────────────────────────────
# Reworked 2026-10-27 to the Sourcing Deal style. Old keys on existing deals
# are mapped once at startup by main._migrate_sales_stages_once:
# requirement / availability -> screening, quoted -> quote,
# confirmed / invoiced -> sales_order, delivered -> received.
SALES_STAGES = [
    ("lead",           "Lead Generated"),        # was "Lead / Enquiry" (2026-11-10)
    ("pricing",        "Pricing Added"),          # 2026-11-10
    ("contacted",      "Contacted"),
    ("screening",      "Screening"),
    ("pricing_approval", "Pricing Approval"),     # 2026-11-10: Level 1, before Quote
    ("quote",          "Quote"),
    ("negotiation",    "Negotiations"),
    ("sales_order",    "Sales Order"),   # was "Invoice / Sales Order" (2026-11-11)
    # "purchase_order" removed 2026-11-01 — customer PO stage dropped from Buyer Deals
    # Won / Lost decided before Payment; Closed is the final stage (2026-12-08, Pankaj)
    ("won",            "Won"),
    ("lost",           "Lost"),
    ("payment",        "Payment"),
    ("received",       "Stock Handover"),         # was "Stock Received" (2026-11-10)
    ("closed",         "Closed"),
]

# Items under each Buyer Deal stage (stored in crm_sales_steps), same kinds as
# SOURCING_STAGE_STEPS. Quote's document is the latest quote generated for the
# deal — shown automatically. "documents" holds the Deal Info Upload section.
SALES_STAGE_STEPS = {
    "pricing_approval": [
        ("pricing_l1", "Level 1", "approval"),
    ],
    "screening": [
        ("screening_assign", "Assign to Screening", "user"),   # was "Assign to Inspection" (2026-11-06)
        ("screening_report", "Screening Report", "file"),      # was "Inspection Report"
    ],
    "quote": [
        ("quote_l1", "Level 1", "approval"),
        ("quote_l2", "Level 2", "approval"),
    ],
    "negotiation": [
        ("negotiation_l1", "Level 1", "approval"),
        ("negotiation_quote", "Updated Quote", "file"),
    ],
    "sales_order": [
        ("so_l1", "Level 1", "approval"),
        # Level 2 removed (2026-11-11, Pankaj): Level 1 only
        ("so_file", "PO", "file"),
    ],
    "payment": [
        ("payment_l1", "Level 1", "approval"),
        ("payment_invoice", "Invoice", "file"),
    ],
    "received": [
        ("received_assign", "Assign to Inventory", "user"),
    ],
    "documents": [
        ("doc_sales_invoice", "Sales Invoice", "file"),
        ("doc_purchase_order", "Purchase Order", "file"),
        ("doc_eway_bill", "E-way Bill", "file"),
        ("doc_quote", "Quote", "file"),
        ("doc_sales_order", "Sales Order", "file"),               # Documents card (2026-11-11)
        ("doc_product_data_sheet", "Product Data Sheet", "file"),
    ],
}
SALES_STEP_INDEX = {key: (stage, label, kind)
                    for stage, steps in SALES_STAGE_STEPS.items()
                    for key, label, kind in steps}

# ── MATERIAL TYPES ────────────────────────────────────────────────────────────
MATERIAL_TYPES = [
    ("as_is_untested",  "As-Is Untested"),
    ("as_is_tested",    "As-Is Tested / Graded"),
    ("as_is_graded",    "As-Is Graded"),
    ("partially_refurb","Partially Refurbished"),
    ("refurb_full",     "Fully Refurbished"),
    ("scrap_parts",     "Scrap / Parts Only"),
    ("bulk_mix",        "Bulk Mixed Lot"),
]

GRADES = ["A", "B", "C", "D", "Mix", "As-Is", "Scrap"]
PRIORITIES = ["low", "medium", "high", "urgent"]
ACTIVITY_TYPES = ["call", "whatsapp", "visit", "email", "meeting", "note"]
ACTIVITY_OUTCOMES = ["interested", "not_interested", "callback", "order_placed",
                     "no_answer", "followup", "done", "rescheduled"]


class CRMContact(Base):
    """Unified buyer + supplier contact registry."""
    __tablename__ = "crm_contacts"

    id               = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    from_entity      = Column(String(100), nullable=True)  # From Entity (2026-11-10, approved): issuing company entity, defaults to the creator's entity
    contact_code     = Column(String(20), unique=True, nullable=False, index=True)  # CRM0001
    contact_type     = Column(String(20), default="supplier")  # supplier / buyer / both
    company_name     = Column(String(200), nullable=False, index=True)
    contact_person   = Column(String(100), nullable=True)
    phone            = Column(String(20),  nullable=True, index=True)
    whatsapp         = Column(String(20),  nullable=True)
    email            = Column(String(100), nullable=True)
    gstin            = Column(String(20),  nullable=True)
    pan              = Column(String(20),  nullable=True)
    address          = Column(Text,        nullable=True)
    city             = Column(String(100), nullable=True)
    state            = Column(String(100), nullable=True)
    pincode          = Column(String(10),  nullable=True)
    # supplier classification
    source_type      = Column(String(30),  nullable=True)   # recycler/refurb/endcust/trader/indiv/online
    # buyer classification
    buyer_type       = Column(String(30),  nullable=True)   # corp_buyer/dealer/online_seller/export/retail/gov
    credit_limit     = Column(Numeric(14, 2), default=0)
    credit_days      = Column(Integer,     nullable=True)   # Credit Days (2026-11-10, Master Data crm_credit_days)
    outstanding      = Column(Numeric(14, 2), default=0)
    tags             = Column(String(300), nullable=True)   # comma-separated
    notes            = Column(Text,        nullable=True)
    status           = Column(String(20),  default="inactive")   # active/inactive/blacklisted — Active only when KYC + Credit verified
    assigned_to      = Column(String(50),  nullable=True)
    created_by       = Column(String(50),  nullable=True)
    created_at       = Column(DateTime,    default=app_now)
    updated_at       = Column(DateTime,    default=app_now, onupdate=app_now)
    is_trashed       = Column(Boolean,     default=False, nullable=False, server_default="false")

    # DPDPA 2023 readiness (Nov-2025 rules; enforcement May-2027).
    # Fields land now; trigger-based enforcement deferred to Phase 1.5.
    consent_recorded      = Column(Boolean,  nullable=False, default=False)
    consent_at            = Column(DateTime, nullable=True)
    consent_source        = Column(String(40), nullable=True)  # telecalling_mobile|webform|whatsapp_optin|dealer_signup
    do_not_contact        = Column(Boolean,  nullable=False, default=False, index=True)
    do_not_contact_reason = Column(String(200), nullable=True)

    # ── KYC Documents (Add Account page) ────────────────────────────────────
    gstin_doc_path          = Column(String(255), nullable=True)
    pan_doc_path            = Column(String(255), nullable=True)
    bank_cheque_number      = Column(String(50),  nullable=True)
    bank_cheque_doc_path    = Column(String(255), nullable=True)
    msme_number             = Column(String(50),  nullable=True)
    msme_doc_path           = Column(String(255), nullable=True)
    director1_id_number     = Column(String(50),  nullable=True)
    director1_doc_path      = Column(String(255), nullable=True)
    director2_id_number     = Column(String(50),  nullable=True)
    director2_doc_path      = Column(String(255), nullable=True)
    # Vendor Form (2026-11-15, Pankaj — approved): one more KYC document, hidden for Buyers.
    vendor_form_number      = Column(String(50),  nullable=True)
    vendor_form_doc_path    = Column(String(255), nullable=True)

    # ── KYC verification (Account Detail "Verify KYC" action) ───────────────
    kyc_verified    = Column(Boolean,  nullable=False, default=False, server_default="false")
    kyc_verified_by = Column(String(50), nullable=True)
    kyc_verified_at = Column(DateTime, nullable=True)
    # Credit verification (Management) — 2026-11-01
    credit_verified    = Column(Boolean,  nullable=False, default=False, server_default="false")
    credit_verified_by = Column(String(50), nullable=True)
    credit_verified_at = Column(DateTime, nullable=True)
    # Verify Credit modal (2026-11-06, Pankaj — approved): the limit before
    # this verification and the reason given; credit_limit holds the new one.
    credit_old_limit     = Column(Numeric(14, 2), nullable=True)
    credit_verify_reason = Column(Text, nullable=True)

    def apply_account_status(self) -> None:
        """Active only when both KYC and Credit are verified; blacklisted stays."""
        if self.status == "blacklisted":
            return
        self.status = "active" if (self.kyc_verified and self.credit_verified) else "inactive"

    sourcing_deals   = relationship("CRMSourcingDeal",    back_populates="contact", lazy="select")
    sales_opps       = relationship("CRMSalesOpportunity", back_populates="contact", lazy="select")
    activities       = relationship("CRMActivity",         back_populates="contact", lazy="select")
    quotes           = relationship("CRMQuote",            back_populates="contact", lazy="select")
    contact_numbers  = relationship("CRMContactNumber",    back_populates="contact",
                                    cascade="all, delete-orphan",
                                    order_by="CRMContactNumber.sort_order")
    locations = relationship(
        "CRMContactLocation", back_populates="contact",
        cascade="all, delete-orphan", order_by="CRMContactLocation.sort_order",
    )


class CRMContactLocation(Base):
    """A site/branch location for a CRM contact (one contact → many locations).

    Sits alongside the contact's own Company Details address (which is left
    untouched) — this is the "Locations" section on the New/Edit Account form.
    Each location owns its own set of CRMContactNumber rows (moved here from
    being contact-level, per the 2026-09-23 Locations feature).
    """
    __tablename__ = "crm_contact_locations"

    id            = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    contact_id    = Column(UUID(as_uuid=True), ForeignKey("crm_contacts.id"), nullable=False, index=True)
    contact_email = Column(String(100), nullable=True)
    address       = Column(String(300), nullable=True)
    city          = Column(String(100), nullable=True)
    state         = Column(String(100), nullable=True)
    sort_order    = Column(Integer, default=0)
    created_at    = Column(DateTime, default=app_now)

    contact = relationship("CRMContact", back_populates="locations")
    contact_numbers = relationship(
        "CRMContactNumber", back_populates="location",
        cascade="all, delete-orphan", order_by="CRMContactNumber.sort_order",
    )


class CRMContactNumber(Base):
    """Additional person + phone entries for a contact location (one location → many numbers).

    The parent CRMContact keeps its single primary `phone`/`whatsapp`; this child
    table holds the extra people/numbers added via the "Contact Numbers" section
    nested under each Location on the New/Edit Contact form. Managed as line-items
    (cascade delete-orphan), mirroring CRMQuoteItem / CRMPOLineItem.

    `contact_id` is legacy (pre-2026-09-24 rows were linked directly to the
    contact, before the Locations feature existed) — left in place, unused by
    new writes, rather than dropped. `location_id` is the live FK going forward.
    """
    __tablename__ = "crm_contact_numbers"

    id          = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    contact_id  = Column(UUID(as_uuid=True), ForeignKey("crm_contacts.id"), nullable=True, index=True)
    location_id = Column(UUID(as_uuid=True), ForeignKey("crm_contact_locations.id"), nullable=True, index=True)
    person_role = Column(String(30),  nullable=True)   # Directors/Finance/Manager/Other
    person_name = Column(String(100), nullable=True)
    phone       = Column(String(20),  nullable=True)
    email       = Column(String(100), nullable=True)
    sort_order  = Column(Integer,     default=0)
    created_at  = Column(DateTime,    default=app_now)

    contact = relationship("CRMContact", back_populates="contact_numbers")
    location = relationship("CRMContactLocation", back_populates="contact_numbers")


class CRMSourcingDeal(Base):
    """Purchase/sourcing pipeline — from lead to lot creation."""
    __tablename__ = "crm_sourcing_deals"

    id                   = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    from_entity          = Column(String(100), nullable=True)  # From Entity (2026-11-10, approved): issuing company entity, defaults to the creator's entity
    deal_number          = Column(String(30), unique=True, nullable=False, index=True)  # SD-2025-0001
    contact_id           = Column(UUID(as_uuid=True), ForeignKey("crm_contacts.id"), nullable=True, index=True)
    title                = Column(String(300), nullable=False)
    source_type          = Column(String(30),  nullable=True)
    device_type          = Column(String(50),  nullable=True)   # laptop/desktop/mix/tablet
    est_quantity         = Column(Integer,     nullable=True)
    material_type        = Column(String(30),  nullable=True)
    # financials
    asking_price_unit    = Column(Numeric(10, 2), nullable=True)
    asking_price_total   = Column(Numeric(14, 2), nullable=True)
    our_offer_unit       = Column(Numeric(10, 2), nullable=True)
    our_offer_total      = Column(Numeric(14, 2), nullable=True)
    final_price_unit     = Column(Numeric(10, 2), nullable=True)
    final_price_total    = Column(Numeric(14, 2), nullable=True)
    # pipeline
    stage                = Column(String(30),  default="lead", index=True)
    # inspection
    inspection_date      = Column(Date,        nullable=True)
    inspection_result    = Column(String(20),  nullable=True)   # pass/fail/conditional
    inspection_notes     = Column(Text,        nullable=True)
    # logistics
    expected_pickup_date = Column(Date,        nullable=True)
    expected_close_date  = Column(Date,        nullable=True)   # Expected Close Date (2026-11-10, approved)
    gtm                  = Column(String(100), nullable=True)   # GTM (2026-12-09, approved): Master Data "gtm"
    oem                  = Column(String(100), nullable=True)   # OEM (2026-12-09, approved): Master Data Device Brands
    payment_advance_pct  = Column(Integer,     default=0)
    payment_terms        = Column(Text,        nullable=True)
    # outcome
    linked_lot_id        = Column(UUID(as_uuid=True), ForeignKey("lots.id"), nullable=True)
    win_loss_reason      = Column(Text,        nullable=True)
    # Won / Lost before Payment, then Closed (2026-12-08, Pankaj — approved schema change):
    # outcome keeps Won / Lost after the deal is Closed; the dates record each step.
    outcome              = Column(String(10),  nullable=True)   # won / lost
    won_at               = Column(DateTime,    nullable=True)
    lost_at              = Column(DateTime,    nullable=True)
    closed_at            = Column(DateTime,    nullable=True)
    # metadata
    assigned_to          = Column(String(50),  nullable=True)
    priority             = Column(String(10),  default="medium")
    notes                = Column(Text,        nullable=True)
    product_records_file = Column(String(500), nullable=True)   # stored filename under uploads/crm/
    purchase_invoice_path= Column(String(500), nullable=True)   # stored filename under uploads/crm/
    purchase_order_path  = Column(String(500), nullable=True)   # stored filename under uploads/crm/
    eway_bill_path       = Column(String(500), nullable=True)   # stored filename under uploads/crm/
    quote_received_path  = Column(String(500), nullable=True)   # stored filename under uploads/crm/
    created_by           = Column(String(50),  nullable=True)
    created_at           = Column(DateTime,    default=app_now)
    updated_at           = Column(DateTime,    default=app_now, onupdate=app_now)

    contact    = relationship("CRMContact", back_populates="sourcing_deals")
    activities = relationship("CRMActivity", foreign_keys="CRMActivity.deal_id",
                              primaryjoin="and_(CRMActivity.deal_id == CRMSourcingDeal.id, "
                                          "CRMActivity.deal_type == 'sourcing')",
                              lazy="select", overlaps="activities")
    po_line_items = relationship("CRMSourcingDealLineItem", back_populates="deal",
                                 cascade="all, delete-orphan",
                                 order_by="CRMSourcingDealLineItem.sort_order")


class CRMSourcingStep(Base):
    """One Stage Progress item on a Sourcing Deal (2026-10-27): an assigned
    user, an approval or an attached document — see SOURCING_STAGE_STEPS.
    Approved on dbdiagram.io."""
    __tablename__ = "crm_sourcing_steps"
    __table_args__ = (UniqueConstraint("deal_id", "step_key", name="uq_crm_sourcing_steps_deal_step"),)

    id          = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    deal_id     = Column(UUID(as_uuid=True), ForeignKey("crm_sourcing_deals.id"), nullable=False, index=True)
    stage       = Column(String(30),  nullable=False)
    step_key    = Column(String(40),  nullable=False)
    assigned_to = Column(String(50),  nullable=True)    # username
    status      = Column(String(20),  nullable=False, default="pending")  # pending / approved / rejected / done
    file_path   = Column(String(500), nullable=True)    # stored filename under uploads/crm/
    acted_by    = Column(String(50),  nullable=True)    # who approved / rejected / attached
    acted_at    = Column(DateTime,    nullable=True)
    note        = Column(Text,        nullable=True)    # approval remark
    created_by  = Column(String(50),  nullable=True)
    created_at  = Column(DateTime,    default=app_now)
    updated_at  = Column(DateTime,    default=app_now, onupdate=app_now)


class CRMSalesStep(Base):
    """One Stage Progress item on a Buyer Deal (2026-10-27) — an assigned user,
    an approval or an attached document (SALES_STAGE_STEPS). Same shape as
    crm_sourcing_steps. Approved on dbdiagram.io."""
    __tablename__ = "crm_sales_steps"
    __table_args__ = (UniqueConstraint("deal_id", "step_key", name="uq_crm_sales_steps_deal_step"),)

    id          = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    deal_id     = Column(UUID(as_uuid=True), ForeignKey("crm_sales_opportunities.id"), nullable=False, index=True)
    stage       = Column(String(30),  nullable=False)
    step_key    = Column(String(40),  nullable=False)
    assigned_to = Column(String(50),  nullable=True)
    status      = Column(String(20),  nullable=False, default="pending")  # pending / approved / rejected / done
    file_path   = Column(String(500), nullable=True)
    acted_by    = Column(String(50),  nullable=True)
    acted_at    = Column(DateTime,    nullable=True)
    note        = Column(Text,        nullable=True)
    created_by  = Column(String(50),  nullable=True)
    created_at  = Column(DateTime,    default=app_now)
    updated_at  = Column(DateTime,    default=app_now, onupdate=app_now)


class CRMSalesOpportunity(Base):
    """Sales opportunity pipeline — from enquiry to sale linkage."""
    __tablename__ = "crm_sales_opportunities"

    id                 = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    from_entity        = Column(String(100), nullable=True)  # From Entity (2026-11-10, approved): issuing company entity, defaults to the creator's entity
    opp_number         = Column(String(30), unique=True, nullable=False, index=True)  # OPP-2025-0001
    contact_id         = Column(UUID(as_uuid=True), ForeignKey("crm_contacts.id"), nullable=True, index=True)
    title              = Column(String(300), nullable=False)
    buyer_type         = Column(String(30),  nullable=True)
    device_type        = Column(String(50),  nullable=True)
    required_qty       = Column(Integer,     nullable=True)
    material_type      = Column(String(30),  nullable=True)
    grade_required     = Column(String(10),  nullable=True)   # A/B/C/D/Mix
    budget_per_unit    = Column(Numeric(10, 2), nullable=True)
    # pipeline
    stage              = Column(String(30),  default="lead", index=True)
    quote_id           = Column(UUID(as_uuid=True), ForeignKey("crm_quotes.id"), nullable=True)
    linked_sale_ids    = Column(Text,        nullable=True)   # comma-sep sale UUIDs
    expected_close_date= Column(Date,        nullable=True)
    gtm                = Column(String(100), nullable=True)   # GTM (2026-12-09, approved)
    oem                = Column(String(100), nullable=True)   # OEM (2026-12-09, approved)
    estimated_value    = Column(Numeric(14, 2), nullable=True)
    cost_total         = Column(Numeric(14, 2), nullable=True)   # Our Cost (2026-12-26, approved): margin when no lot is linked
    win_loss_reason    = Column(Text,        nullable=True)
    # Won / Lost before Payment, then Closed (2026-12-08, Pankaj — approved schema change)
    outcome            = Column(String(10),  nullable=True)   # won / lost
    won_at             = Column(DateTime,    nullable=True)
    lost_at            = Column(DateTime,    nullable=True)
    closed_at          = Column(DateTime,    nullable=True)
    # metadata
    assigned_to        = Column(String(50),  nullable=True)
    priority           = Column(String(10),  default="medium")
    notes              = Column(Text,        nullable=True)
    product_records_file = Column(String(500), nullable=True)  # stored filename under uploads/crm/
    created_by         = Column(String(50),  nullable=True)
    created_at         = Column(DateTime,    default=app_now)
    updated_at         = Column(DateTime,    default=app_now, onupdate=app_now)

    contact    = relationship("CRMContact",  back_populates="sales_opps")
    quote      = relationship("CRMQuote",    back_populates="opportunity", foreign_keys=[quote_id])
    activities = relationship("CRMActivity", foreign_keys="CRMActivity.deal_id",
                              primaryjoin="and_(CRMActivity.deal_id == CRMSalesOpportunity.id, "
                                          "CRMActivity.deal_type == 'sales')",
                              lazy="select", overlaps="sourcing_deal_activities")


class CRMQuote(Base):
    """Sales quotation header."""
    __tablename__ = "crm_quotes"

    id              = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    from_entity     = Column(String(100), nullable=True)  # From Entity (2026-11-10, approved): issuing company entity, defaults to the creator's entity
    quote_number    = Column(String(30), unique=True, nullable=False, index=True)  # QT-2025-0001
    contact_id      = Column(UUID(as_uuid=True), ForeignKey("crm_contacts.id"), nullable=True, index=True)
    # Supplier quote raised from a Sourcing Deal (2026-11-01); null = buyer quote
    sourcing_deal_id = Column(UUID(as_uuid=True), ForeignKey("crm_sourcing_deals.id"), nullable=True, index=True)
    # Buyer Deal this quote belongs to (2026-11-01) — a deal can hold several;
    # CRMSalesOpportunity.quote_id stays the deal's latest/current quote.
    opportunity_id  = Column(UUID(as_uuid=True), ForeignKey("crm_sales_opportunities.id"), nullable=True, index=True)
    quote_date      = Column(Date,        default=app_now)
    valid_until     = Column(Date,        nullable=True)
    payment_terms   = Column(String(200), nullable=True)
    special_conditions = Column(Text,     nullable=True)
    notes           = Column(Text, nullable=True)        # Notes (2026-11-23, Pankaj — approved)
    total_amount    = Column(Numeric(14, 2), default=0)
    status          = Column(String(20),  default="draft")  # draft/sent/negotiating/accepted/rejected/expired
    sent_at         = Column(DateTime,    nullable=True)
    created_by      = Column(String(50),  nullable=True)
    created_at      = Column(DateTime,    default=app_now)
    updated_at      = Column(DateTime,    default=app_now, onupdate=app_now)

    # ── Customer Payments (Accounts) — Complete Payment / Upload Invoice ────
    payment_status       = Column(String(20), nullable=False, default="pending")  # pending/paid
    utr_number           = Column(String(100), nullable=True)
    payment_snapshot_path= Column(String(255), nullable=True)
    invoice_path         = Column(String(255), nullable=True)
    # Ship To (2026-12-10, Pankaj): False / NULL = same as the customer (Bill To)
    # address; True = the separate shipping address below, printed under Ship To
    # (and on a Sales Order made from this quotation).
    ship_to_different    = Column(Boolean, nullable=True, default=False)
    ship_address         = Column(Text, nullable=True)
    ship_city            = Column(String(100), nullable=True)
    ship_state           = Column(String(100), nullable=True)

    contact     = relationship("CRMContact",          back_populates="quotes")
    items       = relationship("CRMQuoteItem",         back_populates="quote",
                               cascade="all, delete-orphan", order_by="CRMQuoteItem.sort_order")
    opportunity = relationship("CRMSalesOpportunity",  back_populates="quote",
                               foreign_keys="CRMSalesOpportunity.quote_id")


class CRMQuoteItem(Base):
    """Individual line item in a sales quote."""
    __tablename__ = "crm_quote_items"

    id            = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    quote_id      = Column(UUID(as_uuid=True), ForeignKey("crm_quotes.id"), nullable=False, index=True)
    line_number   = Column(Integer,     nullable=False, default=1)
    device_type   = Column(String(100), nullable=False)   # "Laptop HP EliteBook 840 G5"
    material_type = Column(String(30),  nullable=True)
    grade         = Column(String(10),  nullable=True)    # A/B/C/D/AsIs
    # Same master list the PO line items draw on — master_options('po_category').
    # Free-text width (not an enum) because the list is operator-editable from
    # Master Data; constraining it in the DB would break the moment someone
    # adds a category there.
    po_category   = Column(String(100), nullable=True)
    quantity      = Column(Integer,     nullable=False, default=1)
    unit_price    = Column(Numeric(10, 2), nullable=False)
    total_price   = Column(Numeric(14, 2), nullable=False)
    specs_note    = Column(Text,        nullable=True)    # "i5 8th Gen, 8GB, 256SSD"
    sort_order    = Column(Integer,     default=0)
    # Line specs (2026-11-16, Pankaj — approved schema change): the same fields
    # as Telecaller quotations; also what Ready-for-Sale tags are matched on.
    device_category = Column(String(50),  nullable=True)
    make            = Column(String(100), nullable=True)
    cpu             = Column(String(100), nullable=True)
    cpu_gen         = Column(String(50),  nullable=True)
    ram             = Column(String(30),  nullable=True)
    storage         = Column(String(30),  nullable=True)
    # Line kind (2026-12-09, approved): product | service | solution, the Line Item
    # Master row picked, and a copy of its category (device_type keeps its name).
    item_kind       = Column(String(10),  nullable=True, default="product")
    line_item_id    = Column(UUID(as_uuid=True), ForeignKey("line_item_master.id"), nullable=True)
    item_category   = Column(String(100), nullable=True)

    quote = relationship("CRMQuote", back_populates="items")


class CRMActivity(Base):
    """All interactions: calls, WhatsApp, visits, notes — against contacts or deals."""
    __tablename__ = "crm_activities"

    id                   = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    contact_id           = Column(UUID(as_uuid=True), ForeignKey("crm_contacts.id"), nullable=True, index=True)
    deal_id              = Column(UUID(as_uuid=True), nullable=True, index=True)   # sourcing or sales opp UUID
    deal_type            = Column(String(20), nullable=True)           # sourcing / sales
    activity_type        = Column(String(20), default="call")          # call/whatsapp/visit/email/meeting/note
    direction            = Column(String(10), nullable=True)           # inbound/outbound
    summary              = Column(Text,       nullable=False)
    outcome              = Column(String(30), nullable=True)
    performed_by         = Column(String(50), nullable=False)
    activity_date        = Column(DateTime,   default=app_now)
    next_followup        = Column(DateTime,   nullable=True, index=True)
    followup_assigned_to = Column(String(50), nullable=True)
    followup_done        = Column(Boolean,    default=False, index=True)
    created_at           = Column(DateTime,   default=app_now)

    contact = relationship("CRMContact", back_populates="activities")


class GradePriceMatrix(Base):
    """Admin-configurable buy/sell price benchmarks by device type + grade + material."""
    __tablename__ = "crm_grade_price_matrix"

    id          = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    device_type = Column(String(100), nullable=False, index=True)  # Laptop, Desktop, Monitor…
    grade       = Column(String(10),  nullable=False)              # A/B/C/D/Mix/Scrap
    material_type = Column(String(30), nullable=True)              # as_is_tested, refurb_full…
    brand       = Column(String(50),  nullable=True)               # optional brand filter

    # Price benchmarks (₹ per unit)
    min_buy_price  = Column(Numeric(10, 2), nullable=True)   # floor buying price
    max_buy_price  = Column(Numeric(10, 2), nullable=True)   # ceiling buying price
    target_sell    = Column(Numeric(10, 2), nullable=True)   # expected sale price
    min_margin_pct = Column(Numeric(5, 2),  default=15.0)    # minimum acceptable margin %

    notes      = Column(Text,       nullable=True)
    updated_by = Column(String(50), nullable=True)
    updated_at = Column(DateTime,   default=app_now, onupdate=app_now)
    created_at = Column(DateTime,   default=app_now)


class CRMPurchaseOrder(Base):
    """Formal PO sent to supplier, linked from sourcing deal."""
    __tablename__ = "crm_purchase_orders"

    id                    = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    from_entity           = Column(String(100), nullable=True)  # From Entity (2026-11-10, approved): issuing company entity, defaults to the creator's entity
    po_number             = Column(String(30),  unique=True, nullable=False, index=True)  # PO-2025-0001
    deal_id               = Column(UUID(as_uuid=True), ForeignKey("crm_sourcing_deals.id"), nullable=True)
    contact_id            = Column(UUID(as_uuid=True), ForeignKey("crm_contacts.id"), nullable=True, index=True)
    po_date               = Column(Date,         nullable=False, default=app_now)
    expected_delivery_date= Column(Date,         nullable=True)
    supplier_gstin        = Column(String(20),   nullable=True)
    delivery_address      = Column(Text,         nullable=True)
    delivery_city         = Column(String(100),  nullable=True)
    delivery_state        = Column(String(100),  nullable=True)
    delivery_pincode      = Column(String(10),   nullable=True)
    payment_terms         = Column(Text,         nullable=True)
    advance_amount        = Column(Numeric(14,2), nullable=True)
    total_amount          = Column(Numeric(14,2), default=0)      # sum of line items (grand total)
    offer_total           = Column(Numeric(14,2), nullable=True)  # our offer price (manually entered)
    status                = Column(String(20),   default="draft")  # draft/issued/acknowledged/received/cancelled
    issued_by             = Column(String(50),   nullable=True)
    issued_at             = Column(DateTime,     nullable=True)
    notes                 = Column(Text,         nullable=True)
    created_by            = Column(String(50),   nullable=True)
    created_at            = Column(DateTime,     default=app_now)
    updated_at            = Column(DateTime,     default=app_now, onupdate=app_now)

    # ── Supplier Payments (Accounts) — Complete Payment / Upload Invoice ────
    payment_status        = Column(String(20),   nullable=False, default="pending")  # pending/paid
    utr_number            = Column(String(100),  nullable=True)
    payment_snapshot_path = Column(String(255),  nullable=True)
    invoice_path          = Column(String(255),  nullable=True)
    # Accounts verification (Accounts Dashboard Verify) — 2026-11-01
    verified      = Column(Boolean, nullable=False, default=False, server_default="false")
    verified_by   = Column(String(50), nullable=True)
    verified_at   = Column(DateTime, nullable=True)

    contact    = relationship("CRMContact",       foreign_keys=[contact_id])
    deal       = relationship("CRMSourcingDeal",  foreign_keys=[deal_id])
    line_items = relationship("CRMPOLineItem",    back_populates="po",
                              cascade="all, delete-orphan", order_by="CRMPOLineItem.sort_order")


class CRMSourcingDealLineItem(Base):
    """Draft PO line items accumulated on a Sourcing Deal (via 'Add PO Items').
    Copied into CRMPOLineItem when a PO is generated from the deal. Mirrors the
    CRMPOLineItem shape."""
    __tablename__ = "crm_sourcing_deal_line_items"

    id          = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    deal_id     = Column(UUID(as_uuid=True), ForeignKey("crm_sourcing_deals.id"), nullable=False, index=True)
    item_name   = Column(String(200), nullable=False)
    description = Column(Text,         nullable=True)
    po_category = Column(String(100),  nullable=True)
    lot_number  = Column(String(50),   nullable=True)
    device_type = Column(String(100),  nullable=True)
    grade       = Column(String(10),   nullable=True)
    quantity    = Column(Integer,      nullable=False, default=1)
    unit_price  = Column(Numeric(10, 2), nullable=False, default=0)
    total_price = Column(Numeric(14, 2), nullable=False, default=0)
    offer_price = Column(Numeric(14, 2), nullable=True)   # our negotiated offer for this line, set via the Offer Price modal
    sort_order  = Column(Integer,      default=0)

    deal = relationship("CRMSourcingDeal", back_populates="po_line_items")


class CRMPOLineItem(Base):
    __tablename__ = "crm_po_line_items"

    id          = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    po_id       = Column(UUID(as_uuid=True), ForeignKey("crm_purchase_orders.id"), nullable=False)
    item_name   = Column(String(200), nullable=True)
    description = Column(String(300), nullable=True)
    po_category = Column(String(100), nullable=True)
    lot_number  = Column(String(50),  nullable=True)
    device_type = Column(String(100), nullable=True)
    grade       = Column(String(10),  nullable=True)
    quantity    = Column(Integer,     nullable=False, default=1)
    unit_price  = Column(Numeric(10,2), nullable=False)
    total_price = Column(Numeric(14,2), nullable=False)
    sort_order  = Column(Integer,     default=0)

    po = relationship("CRMPurchaseOrder", back_populates="line_items")


class SupplierPayment(Base):
    """Payment made to a supplier against a lot or PO."""
    __tablename__ = "supplier_payments"

    id            = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    contact_id    = Column(UUID(as_uuid=True), ForeignKey("crm_contacts.id"), nullable=True)
    lot_id        = Column(UUID(as_uuid=True), ForeignKey("lots.id"), nullable=True)
    po_id         = Column(UUID(as_uuid=True), ForeignKey("crm_purchase_orders.id"), nullable=True)
    sourcing_deal_id = Column(UUID(as_uuid=True), ForeignKey("crm_sourcing_deals.id"), nullable=True)
    payment_date  = Column(Date, nullable=False, default=date.today)
    amount        = Column(Numeric(14, 2), nullable=False)
    payment_mode  = Column(String(20), nullable=True)   # cash/upi/neft/cheque/rtgs
    reference_no  = Column(String(100), nullable=True)  # UTR / cheque no
    is_advance    = Column(Boolean, default=False)
    notes         = Column(Text, nullable=True)
    invoice_path       = Column(String(255), nullable=True)
    payment_photo_path = Column(String(255), nullable=True)
    created_by    = Column(String(50), nullable=True)
    created_at    = Column(DateTime, default=app_now)
    # Accounts verification (Accounts Dashboard Verify) — 2026-11-01
    verified      = Column(Boolean, nullable=False, default=False, server_default="false")
    verified_by   = Column(String(50), nullable=True)
    verified_at   = Column(DateTime, nullable=True)

    contact = relationship("CRMContact", foreign_keys=[contact_id])
    lot     = relationship("Lot",        foreign_keys=[lot_id])
    po      = relationship("CRMPurchaseOrder", foreign_keys=[po_id])
    sourcing_deal = relationship("CRMSourcingDeal", foreign_keys=[sourcing_deal_id])


class CustomerReceipt(Base):
    """Payment received from a buyer against a sale or dealer order."""
    __tablename__ = "customer_receipts"

    id               = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    contact_id       = Column(UUID(as_uuid=True), ForeignKey("crm_contacts.id"), nullable=True)
    dealer_id        = Column(UUID(as_uuid=True), ForeignKey("dealers.id"), nullable=True)
    sale_id          = Column(UUID(as_uuid=True), ForeignKey("sales.id"), nullable=True)
    dealer_order_id  = Column(UUID(as_uuid=True), ForeignKey("dealer_orders.id"), nullable=True)
    opportunity_id   = Column(UUID(as_uuid=True), ForeignKey("crm_sales_opportunities.id"), nullable=True)
    receipt_date     = Column(Date, nullable=False, default=date.today)
    amount           = Column(Numeric(14, 2), nullable=False)
    payment_mode     = Column(String(20), nullable=True)
    reference_no     = Column(String(100), nullable=True)
    notes            = Column(Text, nullable=True)
    invoice_path       = Column(String(255), nullable=True)
    payment_photo_path = Column(String(255), nullable=True)
    created_by       = Column(String(50), nullable=True)
    created_at       = Column(DateTime, default=app_now)
    so_id            = Column(UUID(as_uuid=True), ForeignKey("crm_sales_orders.id"), nullable=True)
    # Accounts verification (Accounts Dashboard Verify) — 2026-11-01
    verified      = Column(Boolean, nullable=False, default=False, server_default="false")
    verified_by   = Column(String(50), nullable=True)
    verified_at   = Column(DateTime, nullable=True)

    contact = relationship("CRMContact", foreign_keys=[contact_id])
    dealer  = relationship("Dealer",     foreign_keys=[dealer_id])
    opportunity = relationship("CRMSalesOpportunity", foreign_keys=[opportunity_id])
    sales_order = relationship("CRMSalesOrder", foreign_keys=[so_id])


class CRMSalesOrder(Base):
    """Sales Order — created when a Buyer Deal's quotation passes its final
    (Level 2) approval. Header + items are a snapshot of the quote at that
    moment, so later quote edits never change an issued SO."""
    __tablename__ = "crm_sales_orders"

    id            = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    so_number     = Column(String(30), unique=True, nullable=False, index=True)  # SO-2026-0001
    quote_id      = Column(UUID(as_uuid=True), ForeignKey("crm_quotes.id"), nullable=False, index=True)
    deal_id       = Column(UUID(as_uuid=True), ForeignKey("crm_sales_opportunities.id"), nullable=True, index=True)
    contact_id    = Column(UUID(as_uuid=True), ForeignKey("crm_contacts.id"), nullable=True, index=True)
    so_date       = Column(Date, default=app_now)
    payment_terms = Column(String(200), nullable=True)
    notes         = Column(Text, nullable=True)          # Notes (2026-11-23, Pankaj — approved)
    expected_delivery_date = Column(Date, nullable=True)  # Expected Delivery Date (2026-12-08, Pankaj — approved): date reminders
    total_amount  = Column(Numeric(14, 2), default=0)
    status        = Column(String(20), nullable=False, default="open", server_default="open")  # open / cancelled
    verified      = Column(Boolean, nullable=False, default=False, server_default="false")
    verified_by   = Column(String(50), nullable=True)
    verified_at   = Column(DateTime, nullable=True)
    created_by    = Column(String(50), nullable=True)
    created_at    = Column(DateTime, default=app_now)

    contact = relationship("CRMContact",          foreign_keys=[contact_id])
    quote   = relationship("CRMQuote",            foreign_keys=[quote_id])
    deal    = relationship("CRMSalesOpportunity", foreign_keys=[deal_id])
    items   = relationship("CRMSalesOrderItem", back_populates="sales_order",
                           cascade="all, delete-orphan", order_by="CRMSalesOrderItem.line_number")


class CRMSalesOrderItem(Base):
    """Sales Order line — copied from crm_quote_items at approval."""
    __tablename__ = "crm_sales_order_items"

    id            = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    so_id         = Column(UUID(as_uuid=True), ForeignKey("crm_sales_orders.id"), nullable=False, index=True)
    line_number   = Column(Integer, nullable=False, default=1)
    device_type   = Column(String(100), nullable=False)
    material_type = Column(String(30), nullable=True)
    grade         = Column(String(10), nullable=True)
    po_category   = Column(String(100), nullable=True)
    quantity      = Column(Integer, nullable=False, default=1)
    unit_price    = Column(Numeric(10, 2), nullable=False)
    total_price   = Column(Numeric(14, 2), nullable=False)
    specs_note    = Column(Text, nullable=True)

    sales_order = relationship("CRMSalesOrder", back_populates="items")


# ── ASSIGN LEADS MODULE ───────────────────────────────────────────────────────
LEAD_PLATFORMS = [
    "Facebook", "Instagram", "Google Ads", "LinkedIn",
    "JustDial", "Indiamart", "WhatsApp", "OLX", "Amazon", "Other",
]
LEAD_CONTACT_MODES = ["Phone Call", "WhatsApp", "Email", "In-Person", "Video Call", "SMS"]
LEAD_DEVICE_CATEGORIES = ["Laptop", "Desktop", "Monitor", "Mini PC"]
LEAD_DEALING_GRADES = ["Grade A", "Grade B", "Grade C", "Lot"]
LEAD_WHOM_TO_SELL = ["Corporate", "Retail", "End User"]
LEAD_DEALS_IN = ["Indian", "Imported", "Both"]


class CRMLeadGroup(Base):
    """Ad-campaign / lead-group accordion headers for Assign Leads."""
    __tablename__ = "crm_lead_groups"

    id         = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name       = Column(String(200), nullable=False, index=True)
    created_by = Column(String(50),  nullable=False)
    created_at = Column(DateTime,    default=app_now)
    updated_at = Column(DateTime,    default=app_now, onupdate=app_now)

    leads = relationship("CRMLead", back_populates="group", lazy="select")


class CRMLead(Base):
    """Individual prospect inside a lead group."""
    __tablename__ = "crm_leads"

    id                = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lead_id           = Column(String(20),  unique=True, nullable=False, index=True)  # 12-digit
    group_id          = Column(UUID(as_uuid=True), ForeignKey("crm_lead_groups.id"), nullable=False, index=True)
    lead_date         = Column(Date,        nullable=True)
    platform          = Column(String(100), nullable=True)
    device_categories = Column(Text,        nullable=True)   # JSON array e.g. '["Laptop","Monitor"]'
    purchase_quantity = Column(String(50),  nullable=True)   # was units_expected (Integer) — renamed + freeform
    planning_to_buy   = Column(String(200), nullable=True)
    contact_mode      = Column(String(50),  nullable=True)
    name              = Column(String(200), nullable=True)
    phone             = Column(String(30),  nullable=True)
    email             = Column(String(150), nullable=True)
    address           = Column(Text,        nullable=True)
    call_status       = Column(String(50),  nullable=True)   # last call outcome
    full_remark       = Column(Text,        nullable=True)   # deprecated — call log's full_remarks is now shown instead
    assigned_to       = Column(String(50),  nullable=True, index=True)
    selling_quantity  = Column(String(50),  nullable=True)
    whom_to_sell      = Column(String(30),  nullable=True)   # Corporate, Retail, End User
    deals_in          = Column(String(20),  nullable=True)   # Indian, Imported, Both
    dealing_grades    = Column(Text,        nullable=True)   # JSON array e.g. '["Grade A","Lot"]'
    created_by        = Column(String(50),  nullable=False)
    created_at        = Column(DateTime,    default=app_now)
    updated_at        = Column(DateTime,    default=app_now, onupdate=app_now)

    group = relationship("CRMLeadGroup", back_populates="leads")
    calls = relationship("CRMLeadCall",  back_populates="lead",  lazy="select")


class CRMLeadCall(Base):
    """Call log entry for a lead (Assign Leads module)."""
    __tablename__ = "crm_lead_calls"

    id                = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lead_id           = Column(UUID(as_uuid=True), ForeignKey("crm_leads.id"), nullable=False, index=True)
    calling_date      = Column(Date,        nullable=False)
    followup_date     = Column(Date,        nullable=True)
    outcome           = Column(String(50),  nullable=True)   # shown to users as "Status"
    device_categories = Column(Text,        nullable=True)   # JSON array
    quantity          = Column(String(50),  nullable=True)   # freeform (was Integer)
    full_remarks      = Column(Text,        nullable=True)
    purchase_quantity = Column(String(50),  nullable=True)
    selling_quantity  = Column(String(50),  nullable=True)
    whom_to_sell      = Column(String(30),  nullable=True)   # Corporate, Retail, End User
    deals_in          = Column(String(20),  nullable=True)   # Indian, Imported, Both
    logged_by         = Column(String(50),  nullable=False)
    created_at        = Column(DateTime,    default=app_now)

    lead = relationship("CRMLead", back_populates="calls")



class CRMContactKYCItem(Base):
    """Per-document KYC check (2026-11-15, Pankaj — approved): Accounts' Verify
    KYC pop-up verifies or rejects each document one by one (services/kyc_items.py).
    A rejection notifies whoever added the Account; a new upload of that
    document puts it back to pending. KYC is verified once every document the
    Account has is verified."""
    __tablename__ = "crm_contact_kyc_items"
    __table_args__ = (UniqueConstraint("contact_id", "item", name="uq_crm_contact_kyc_item"),)

    id         = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    contact_id = Column(UUID(as_uuid=True), ForeignKey("crm_contacts.id", ondelete="CASCADE"), nullable=False, index=True)
    item       = Column(String(20), nullable=False)            # gstin / pan / bank_cheque / msme / director1 / director2 / vendor_form
    status     = Column(String(15), nullable=False, default="pending", server_default="pending")   # pending / verified / rejected
    note       = Column(Text, nullable=True)                   # rejection note
    checked_by = Column(String(50), nullable=True)
    checked_at = Column(DateTime, nullable=True)


# ── Deal finished / won helpers (2026-12-08, Pankaj) ───────────────────────────
# Finished = Lost or Closed (or "won" on deals closed before this change, when Won
# was the last stage). Won = the outcome Won, or the old "won" stage.
DEAL_DONE_STAGES = ("won", "lost", "closed")
STAGE_KEYS_NOT_IN_FLOW = ("won", "lost", "closed")   # not reached by Next Stage


def deal_is_won(d) -> bool:
    return getattr(d, "outcome", None) == "won" or getattr(d, "stage", None) == "won"


class DealReopenRequest(Base):
    """ReOpen Request on a Closed Supplier / Customer Deal (2026-12-08, Pankaj —
    approved): raised with a reason from the deal page, listed on the Activity
    Board's "Deal ReOpen Request" card."""
    __tablename__ = "crm_deal_reopen_requests"

    id              = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    deal_kind       = Column(String(10),  nullable=False)          # supplier / customer
    deal_id         = Column(UUID(as_uuid=True), nullable=False, index=True)
    deal_number     = Column(String(30),  nullable=True)
    account_manager = Column(String(50),  nullable=True)           # the deal's assigned user when raised
    reason          = Column(Text,        nullable=False)
    status          = Column(String(20),  nullable=False, default="pending", server_default="pending")
    requested_by    = Column(String(50),  nullable=True)
    requested_at    = Column(DateTime,    default=app_now)
