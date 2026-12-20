"""ORM model for the Round 10 speaking-evaluation attempt audit (migration x6t0p2r4n6s8). Kept out of ai_training.py, whose bytes are pinned by the Day-5C migration manifest."""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.ai_training import _now
from app.models.base import Base, UUIDPKMixin


class SpeakingEvaluationAttempt(UUIDPKMixin, Base):
    """One model call inside a speaking evaluation run (Round 10). Append-only; attempt 2 only ever exists as the single bounded format retry."""
    __tablename__ = "speaking_evaluation_attempts"
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("speaking_evaluation_runs.id", ondelete="RESTRICT"), nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    retry_reason: Mapped[str | None] = mapped_column(String(24))
    problems: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    failure_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
