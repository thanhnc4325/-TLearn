"""A teacher's claim on a consented student sample (see migration f7a1c3d5e8b9)."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDPKMixin


class TrainingReviewClaim(UUIDPKMixin, Base):
    __tablename__ = "training_review_claims"
    __table_args__ = (
        Index("uq_training_claims_active_sample", "sample_id", unique=True, postgresql_where=text("released_at IS NULL")),
        Index("ix_training_claims_teacher_active", "teacher_user_id", postgresql_where=text("released_at IS NULL")),
    )

    sample_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("training_samples.id", ondelete="RESTRICT"), nullable=False
    )
    teacher_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    claimed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"), nullable=False)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    released_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    # Stage 3.1 (migration g8c3e5a7b2d4): a claim stops granting access at expires_at.
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now() + interval '48 hours'"), nullable=False
    )
    release_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)  # teacher | admin | expired


class TrainingClaimEvent(Base):
    """Append-only log written by a DB trigger on every claim / release / expiry."""

    __tablename__ = "training_claim_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    claim_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("training_review_claims.id"), nullable=False)
    sample_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("training_samples.id"), nullable=False)
    teacher_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    event: Mapped[str] = mapped_column(String(16), nullable=False)  # claimed | released | expired
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("clock_timestamp()"), nullable=False)


class TrainingMachineTranscript(Base):
    """Append-only machine (ASR) transcript of a sample, kept apart from the immutable original and from
    teacher corrections (migration h9d4f6b8c3e5a)."""

    __tablename__ = "training_machine_transcripts"
    __table_args__ = (UniqueConstraint("sample_id", "engine", "engine_version", name="uq_training_machine_transcripts"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    sample_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("training_samples.id"), nullable=False)
    engine: Mapped[str] = mapped_column(String(50), nullable=False)
    engine_version: Mapped[str] = mapped_column(String(100), nullable=False, server_default="unknown")
    transcript: Mapped[str] = mapped_column(Text, nullable=False)
    words: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"), nullable=False)
