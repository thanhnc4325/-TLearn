"""Training-data core (DS-1). Three independent sources (student / teacher / external) share ONE
sample table keyed by `source_type`; originals are immutable and every correction, score, review,
consent change and AI reveal is a separate append-only row. PostgreSQL triggers in the migration
re-enforce the rules the services check (defense in depth).

Not applied to any database yet and not wired to any API: see the migration docstring.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDPKMixin, pg_enum
from app.models.enums import (
    TrainingConsentStatus,
    TrainingDatasetVersionStatus,
    TrainingReviewDecision,
    TrainingReviewStage,
    TrainingSampleStatus,
    TrainingSourceType,
    TrainingSplit,
    TrainingTaskType,
)

_NOW = text("now()")


def _ts() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=_NOW, nullable=False)


class TrainingConsent(Base):
    """Append-only. Scoped to ONE recording (`source_record_id`), never to an account, so a later
    consent can never silently cover recordings made before it. Effective state = highest `seq`."""

    __tablename__ = "training_consents"
    __table_args__ = (Index("ix_training_consents_record", "source_record_type", "source_record_id", "seq"),)

    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    source_record_type: Mapped[str] = mapped_column(String(50), nullable=False)  # 'speaking_submission'
    source_record_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    status: Mapped[TrainingConsentStatus] = mapped_column(
        pg_enum(TrainingConsentStatus, "training_consent_status"), nullable=False
    )
    policy_version: Mapped[str] = mapped_column(String(50), nullable=False)
    purpose: Mapped[str] = mapped_column(String(20), nullable=False, server_default="teacher_review", deferred=True)   # deferred: the code may run before migration d2a7x9z1v3b5   # Round 14: this table holds ONLY the Teacher-Review purpose; AI training is user_consents.ai_training
    policy_text_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = _ts()


class TrainingSample(UUIDPKMixin, Base):
    __tablename__ = "training_samples"
    __table_args__ = (
        UniqueConstraint("source_type", "source_record_id", "task_type", name="uq_training_samples_source"),
        CheckConstraint("char_length(audio_sha256) = 64", name="ck_training_samples_sha"),
        Index("ix_training_samples_status", "status"),
        Index("ix_training_samples_audio_sha", "audio_sha256"),
        Index("ix_training_samples_owner", "owner_user_id"),
    )

    source_type: Mapped[TrainingSourceType] = mapped_column(
        pg_enum(TrainingSourceType, "training_source_type"), nullable=False
    )
    task_type: Mapped[TrainingTaskType] = mapped_column(
        pg_enum(TrainingTaskType, "training_task_type"), nullable=False
    )
    source_record_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    source_group: Mapped[str] = mapped_column(String(255), nullable=False)  # speaker/dataset: split unit
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    difficulty: Mapped[str | None] = mapped_column(String(32), nullable=True)
    audio_ref: Mapped[str] = mapped_column(String(1024), nullable=False)
    audio_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    # ---- immutable originals (never rewritten; corrections are revisions) ----
    original_transcript: Mapped[str | None] = mapped_column(Text, nullable=True)
    original_transcript_words: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    ai_evaluation: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    ai_model_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # model/version that made it
    context: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # prompt / reference text / dialogue
    original_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    # ---- the only mutable column (state machine, guarded) ----
    status: Mapped[TrainingSampleStatus] = mapped_column(
        pg_enum(TrainingSampleStatus, "training_sample_status"), nullable=False
    )
    created_at: Mapped[datetime] = _ts()


class TrainingSampleRevision(UUIDPKMixin, Base):
    """Append-only: transcript verification/correction by a reviewer (corrected text may equal the
    original = 'verified as is'). `independent` = recorded BEFORE this author saw the AI result."""

    __tablename__ = "training_sample_revisions"
    __table_args__ = (
        UniqueConstraint("sample_id", "revision_no", name="uq_training_revisions_no"),
        Index("ix_training_revisions_sample", "sample_id"),
    )

    sample_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("training_samples.id", ondelete="RESTRICT"), nullable=False
    )
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False)
    author_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    corrected_transcript: Mapped[str | None] = mapped_column(Text, nullable=True)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    independent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = _ts()


class TrainingSampleScore(UUIDPKMixin, Base):
    """Append-only reference score of one dimension (rubric speaking_eval_v1, 0.5 steps)."""

    __tablename__ = "training_sample_scores"
    __table_args__ = (
        UniqueConstraint("revision_id", "dimension", name="uq_training_scores_dim"),
        CheckConstraint("score >= 0", name="ck_training_scores_nonneg"),
    )

    revision_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("training_sample_revisions.id", ondelete="RESTRICT"), nullable=False
    )
    dimension: Mapped[str] = mapped_column(String(32), nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = _ts()


class TrainingSampleAnnotation(UUIDPKMixin, Base):
    """Append-only free-form teacher annotation (JSONB only for the genuinely flexible payload)."""

    __tablename__ = "training_sample_annotations"
    __table_args__ = (Index("ix_training_annotations_sample", "sample_id"),)

    sample_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("training_samples.id", ondelete="RESTRICT"), nullable=False
    )
    author_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(50), nullable=False)  # e.g. ai_wrong, pronunciation_label
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _ts()


class TrainingSampleReview(UUIDPKMixin, Base):
    """Append-only review/approval history (teacher submit; admin approve/reject/needs_correction)."""

    __tablename__ = "training_sample_reviews"
    __table_args__ = (Index("ix_training_reviews_sample", "sample_id", "created_at"),)

    sample_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("training_samples.id", ondelete="RESTRICT"), nullable=False
    )
    stage: Mapped[TrainingReviewStage] = mapped_column(
        pg_enum(TrainingReviewStage, "training_review_stage"), nullable=False
    )
    decision: Mapped[TrainingReviewDecision] = mapped_column(
        pg_enum(TrainingReviewDecision, "training_review_decision"), nullable=False
    )
    reviewer_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = _ts()


class TrainingAiReveal(UUIDPKMixin, Base):
    """Append-only: when a reviewer was first allowed to see the AI result of a sample. A reveal is
    only possible after that reviewer's independent scores exist; an `independent` revision cannot
    be written after the reveal (enforced by trigger)."""

    __tablename__ = "training_ai_reveals"
    __table_args__ = (UniqueConstraint("sample_id", "user_id", name="uq_training_reveal"),)

    sample_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("training_samples.id", ondelete="RESTRICT"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = _ts()


class TrainingBenchmarkExclusion(UUIDPKMixin, Base):
    """Leakage guard: anything listed here (benchmark/test sample id, audio hash or whole source
    group) can never become a member of a training dataset version."""

    __tablename__ = "training_benchmark_exclusions"
    __table_args__ = (
        UniqueConstraint("kind", "value", name="uq_training_exclusions"),
        CheckConstraint("kind IN ('sample_id','audio_sha256','source_group')", name="ck_training_exclusions_kind"),
    )

    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    value: Mapped[str] = mapped_column(String(255), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = _ts()


class TrainingDataset(UUIDPKMixin, Base):
    __tablename__ = "training_datasets"

    name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    task_type: Mapped[TrainingTaskType] = mapped_column(
        pg_enum(TrainingTaskType, "training_task_type"), nullable=False
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = _ts()


class TrainingDatasetVersion(UUIDPKMixin, Base):
    __tablename__ = "training_dataset_versions"
    __table_args__ = (UniqueConstraint("dataset_id", "version_no", name="uq_training_dataset_versions_no"),)

    dataset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("training_datasets.id", ondelete="RESTRICT"), nullable=False
    )
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[TrainingDatasetVersionStatus] = mapped_column(
        pg_enum(TrainingDatasetVersionStatus, "training_dataset_version_status"),
        nullable=False,
        default=TrainingDatasetVersionStatus.DRAFT,
    )
    seed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    split_ratios: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    member_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = _ts()
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    locked_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class TrainingDatasetMember(UUIDPKMixin, Base):
    __tablename__ = "training_dataset_members"
    __table_args__ = (
        UniqueConstraint("version_id", "sample_id", name="uq_training_members_sample"),
        UniqueConstraint("version_id", "audio_sha256", name="uq_training_members_audio"),
    )

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("training_dataset_versions.id", ondelete="RESTRICT"), nullable=False
    )
    sample_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("training_samples.id", ondelete="RESTRICT"), nullable=False
    )
    audio_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source_group: Mapped[str] = mapped_column(String(255), nullable=False)
    source_type: Mapped[TrainingSourceType] = mapped_column(
        pg_enum(TrainingSourceType, "training_source_type"), nullable=False
    )
    split: Mapped[TrainingSplit | None] = mapped_column(
        pg_enum(TrainingSplit, "training_split"), nullable=True
    )
    created_at: Mapped[datetime] = _ts()
