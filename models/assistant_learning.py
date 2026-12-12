"""OxyPC Assistant learning (2026-12-11, Pankaj — approved schema change).

assistant_queries — every typed question: who asked, what was really answered
(after follow-up / spelling / learned words), whether anything was found, the
lists it touched, thumbs up / down and the record opened next. Feeds the
admin page's "Not answered" list and each user's frequent-question chips.

assistant_learned — words the Assistant learned: `phrase` typed by people
means `means` ("lappy" → "laptop"). source = auto (picked up when a failed
question was re-asked successfully) or admin (taught on the admin page).
Only status = approved pairs are used; an auto pair is approved by an admin,
or on its own once it has been seen 3 times.
"""
import uuid
from sqlalchemy import Boolean, Column, DateTime, Integer, SmallInteger, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from database import Base
from utils.timezone import app_now


class AssistantQuery(Base):
    __tablename__ = "assistant_queries"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    username = Column(String(50), nullable=False, index=True)
    question = Column(String(300), nullable=False)
    asked_as = Column(String(300), nullable=True)        # the question actually answered
    found = Column(Boolean, nullable=False, default=False, index=True)
    categories = Column(String(200), nullable=True)      # lists in the answer, comma-separated
    feedback = Column(SmallInteger, nullable=True)       # 1 = thumbs up, -1 = thumbs down
    opened_ref = Column(String(80), nullable=True)       # first record opened from the answer
    answer_ms = Column(Integer, nullable=True)           # time to answer, in milliseconds (2026-12-13)
    created_at = Column(DateTime, default=app_now, index=True)


class AssistantLearned(Base):
    __tablename__ = "assistant_learned"
    __table_args__ = (UniqueConstraint("phrase", "means", name="uq_assistant_learned_pair"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    phrase = Column(String(80), nullable=False, index=True)
    means = Column(String(120), nullable=False)
    status = Column(String(10), nullable=False, default="pending", index=True)   # pending | approved | rejected
    source = Column(String(10), nullable=False, default="auto")                  # auto | admin
    hits = Column(Integer, nullable=False, default=1)
    created_by = Column(String(50), nullable=True)
    approved_by = Column(String(50), nullable=True)
    created_at = Column(DateTime, default=app_now)
