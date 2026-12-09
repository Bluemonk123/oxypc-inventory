"""Line Item Master (2026-12-09, Pankaj — approved schema change).

One table, three kinds shown as three tabs on /line-item-master:
  product  — one row per Product Master product (pm_product_id); its name is
             "<make> / <model> / <cpu> / <cpu gen> / <ram> / <storage>",
             category = device category.
  service  — typed by hand; category from Master Data "service_category".
  solution — typed by hand; category from Master Data "solution_category".
Owner = one user with the matching designation (Product / Service / Solution
Owner). Manager is not stored: it is the owner's Reports To, read live.
CRM quotation lines pick from this table (crm_quote_items.line_item_id) and
keep a copy of the name and category, so later edits here change no quote.
"""
import uuid
from utils.timezone import app_now
from sqlalchemy import Column, String, Text, Boolean, DateTime, ForeignKey, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from database import Base
from models import product_master as _pm  # noqa: F401  (pm_products must be in the metadata for the FK)

KINDS = ("product", "service", "solution")
KIND_LABELS = {"product": "Product", "service": "Service", "solution": "Solution"}
OWNER_DESIGNATION = {"product": "Product Owner", "service": "Service Owner", "solution": "Solution Owner"}
CATEGORY_MASTER = {"service": "service_category", "solution": "solution_category"}


class LineItemMaster(Base):
    __tablename__ = "line_item_master"
    __table_args__ = (UniqueConstraint("item_kind", "name", name="uq_line_item_kind_name"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    item_kind = Column(String(10), nullable=False, index=True)      # product | service | solution
    name = Column(String(400), nullable=False)
    description = Column(Text, nullable=True)
    category = Column(String(100), nullable=True)
    owner_username = Column(String(50), nullable=True)
    pm_product_id = Column(UUID(as_uuid=True), ForeignKey("pm_products.id"), nullable=True, unique=True)
    is_active = Column(Boolean, nullable=False, default=True)
    created_by = Column(String(50), nullable=True)
    created_at = Column(DateTime, default=app_now)
    updated_at = Column(DateTime, default=app_now, onupdate=app_now)
