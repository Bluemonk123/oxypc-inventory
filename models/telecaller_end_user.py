"""Telecaller End Users (2026-12-11, approved by Pankaj).

End customers a telecaller works with: Customer Name, Phone, Email, Address,
City, State. The user who adds one is its Assigned user. Delete hides the row
(is_trashed) after an audit log entry; nothing is removed from the database.
"""
import uuid
from sqlalchemy import Column, String, Text, Boolean, DateTime
from sqlalchemy.dialects.postgresql import UUID
from database import Base
from utils.timezone import app_now


class TelecallerEndUser(Base):
    __tablename__ = "telecaller_end_users"

    id            = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    customer_name = Column(String(200), nullable=False)
    phone         = Column(String(20), nullable=True)
    email         = Column(String(150), nullable=True)
    address       = Column(Text, nullable=True)
    city          = Column(String(100), nullable=True)
    state         = Column(String(100), nullable=True)
    assigned_to   = Column(String(50), nullable=True, index=True)
    created_by    = Column(String(50), nullable=True)
    created_at    = Column(DateTime, nullable=False, default=app_now)
    updated_at    = Column(DateTime, nullable=True, onupdate=app_now)
    is_trashed    = Column(Boolean, nullable=True, default=False)
