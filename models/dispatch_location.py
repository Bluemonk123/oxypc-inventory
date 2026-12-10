"""Dispatch Locations (2026-12-10, approved by Pankaj).

The places goods leave from. Company Setting keeps the list (Business Name,
Address, State); New Sale / Tag Sale and the Rental / Returnable form pick one
as "Dispatch From", and its details are copied onto the sale / rental
(dispatch_name / dispatch_address / dispatch_state) so a later edit here never
changes a printed document. Switched off, never deleted.
"""
import uuid
from sqlalchemy import Column, String, Text, Boolean, DateTime
from sqlalchemy.dialects.postgresql import UUID
from database import Base
from utils.timezone import app_now


class DispatchLocation(Base):
    __tablename__ = "dispatch_locations"

    id            = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    business_name = Column(String(200), nullable=False)
    address       = Column(Text, nullable=True)
    state         = Column(String(100), nullable=True)
    is_active     = Column(Boolean, nullable=False, default=True)
    created_by    = Column(String(50), nullable=True)
    created_at    = Column(DateTime, nullable=False, default=app_now)
    updated_at    = Column(DateTime, nullable=True, onupdate=app_now)
