"""Model Registry tables (SMS-PRE-1). Additive only; nothing here is read by any
production request path until an Admin switches a task to `resolution_mode=registry`.
Immutability / append-only guarantees are ALSO enforced by PostgreSQL triggers in the
migration (defense in depth, decision D-6) -- the application checks live in
`app/services/ai/model_registry/`."""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, UUIDPKMixin, pg_enum
from app.models.enums import (
    AiEvaluationStatus,
    AiFallbackPolicy,
    AiModelOrigin,
    AiModelStatus,
    AiModelType,
    AiProvider,
    AiResolutionMode,
    AiTask,
)

# Columns that identify a version / determine its outputs: frozen from EVALUATING onward.
FROZEN_VERSION_COLUMNS = (
    "model_id",
    "version_label",
    "provider",
    "origin",
    "artifact_ref",
    "artifact_digest",
    "artifact_sha256",
    "config",
    "config_sha256",
    "dataset_version_ref",
    "training_run_ref",
    "fingerprint",
)


class AiModel(UUIDPKMixin, Base):
    __tablename__ = "ai_models"
    __table_args__ = (
        CheckConstraint(
            "(model_type = 'base' AND base_model_id IS NULL) OR "
            "(model_type <> 'base' AND base_model_id IS NOT NULL)",
            name="ck_ai_models_base_link",
        ),
    )

    key: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    provider: Mapped[AiProvider] = mapped_column(pg_enum(AiProvider, "ai_provider"), nullable=False)
    model_type: Mapped[AiModelType] = mapped_column(
        pg_enum(AiModelType, "ai_model_type"), nullable=False
    )
    base_model_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ai_models.id", ondelete="RESTRICT"), nullable=True
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )

    versions: Mapped[list["AiModelVersion"]] = relationship(back_populates="model")


class AiModelVersion(UUIDPKMixin, Base):
    __tablename__ = "ai_model_versions"
    __table_args__ = (
        UniqueConstraint("model_id", "version_label", name="uq_ai_model_versions_label"),
        CheckConstraint(
            "NOT bootstrap OR origin = 'external_pull'", name="ck_ai_model_versions_bootstrap"
        ),
        # one tag belongs to at most one live (non-archived) version
        Index(
            "uq_ai_model_versions_live_artifact",
            "provider",
            "artifact_ref",
            unique=True,
            postgresql_where=text("status <> 'archived'"),
        ),
        Index("ix_ai_model_versions_status", "status"),
    )

    model_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ai_models.id", ondelete="RESTRICT"), nullable=False
    )
    version_label: Mapped[str] = mapped_column(String(100), nullable=False)
    provider: Mapped[AiProvider] = mapped_column(pg_enum(AiProvider, "ai_provider"), nullable=False)
    origin: Mapped[AiModelOrigin] = mapped_column(
        pg_enum(AiModelOrigin, "ai_model_origin"), nullable=False
    )
    artifact_ref: Mapped[str] = mapped_column(String(512), nullable=False)
    artifact_digest: Mapped[str | None] = mapped_column(String(128), nullable=True)
    artifact_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    config: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    config_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    # Evidence references. Foreign keys are added by migration i0e5f7a9c1d3 (Day-5 remediation M-1); RESTRICT so audit-critical history cannot vanish.
    dataset_version_ref: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ai_dataset_versions.id", ondelete="RESTRICT", name="fk_ai_model_versions_dataset_version"), nullable=True
    )
    training_run_ref: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ai_training_jobs.id", ondelete="RESTRICT", name="fk_ai_model_versions_training_run"), nullable=True
    )
    status: Mapped[AiModelStatus] = mapped_column(
        pg_enum(AiModelStatus, "ai_model_status"),
        nullable=False,
        default=AiModelStatus.REGISTERED,
    )
    evaluation_status: Mapped[AiEvaluationStatus] = mapped_column(
        pg_enum(AiEvaluationStatus, "ai_evaluation_status"),
        nullable=False,
        default=AiEvaluationStatus.NOT_EVALUATED,
    )
    # FK to ai_evaluation_runs is added by migration i0e5f7a9c1d3 (M-1); the DB also checks the run belongs to THIS version/fingerprint (ai_check_passed_run).
    passed_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ai_evaluation_runs.id", ondelete="RESTRICT", name="fk_ai_model_versions_passed_run"), nullable=True
    )
    bootstrap: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_baseline: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    registered_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    registered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    approved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disabled_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    model: Mapped["AiModel"] = relationship(back_populates="versions")
    tasks: Mapped[list["AiModelVersionTask"]] = relationship(back_populates="version")


class AiModelVersionTask(Base):
    """Tasks a version declares itself compatible with."""

    __tablename__ = "ai_model_version_tasks"

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("ai_model_versions.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    task: Mapped[AiTask] = mapped_column(pg_enum(AiTask, "ai_task"), primary_key=True)

    version: Mapped["AiModelVersion"] = relationship(back_populates="tasks")


class AiModelStatusEvent(UUIDPKMixin, Base):
    """Append-only audit trail (UPDATE/DELETE are rejected by a DB trigger)."""

    __tablename__ = "ai_model_status_events"
    __table_args__ = (Index("ix_ai_model_status_events_version", "version_id", "created_at"),)

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("ai_model_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    from_status: Mapped[AiModelStatus | None] = mapped_column(
        pg_enum(AiModelStatus, "ai_model_status"), nullable=True
    )
    to_status: Mapped[AiModelStatus] = mapped_column(
        pg_enum(AiModelStatus, "ai_model_status"), nullable=False
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    evaluation_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ai_evaluation_runs.id", ondelete="RESTRICT", name="fk_ai_model_status_events_evaluation_run"), nullable=True
    )
    extra: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class AiModelTaskConfig(Base):
    """One row per task. Seeded with every task in `settings` mode (== today's behaviour)."""

    __tablename__ = "ai_model_task_configs"

    task: Mapped[AiTask] = mapped_column(pg_enum(AiTask, "ai_task"), primary_key=True)
    resolution_mode: Mapped[AiResolutionMode] = mapped_column(
        pg_enum(AiResolutionMode, "ai_resolution_mode"),
        nullable=False,
        default=AiResolutionMode.SETTINGS,
    )
    fallback_policy: Mapped[AiFallbackPolicy] = mapped_column(
        pg_enum(AiFallbackPolicy, "ai_fallback_policy"),
        nullable=False,
        default=AiFallbackPolicy.NONE,
    )
    fallback_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ai_model_versions.id", ondelete="RESTRICT"), nullable=True
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class AiModelTaskBinding(UUIDPKMixin, Base):
    __tablename__ = "ai_model_task_bindings"
    __table_args__ = (
        Index(
            "uq_ai_task_bindings_one_default",
            "task",
            unique=True,
            postgresql_where=text("is_default AND active"),
        ),
        Index(
            "uq_ai_task_bindings_version",
            "task",
            "version_id",
            unique=True,
            postgresql_where=text("active"),
        ),
        Index("ix_ai_task_bindings_task_active", "task", "active"),
    )

    # Opaque, unguessable id shown to students (never the internal UUID or the tag).
    public_option_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    task: Mapped[AiTask] = mapped_column(pg_enum(AiTask, "ai_task"), nullable=False)
    version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("ai_model_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    selectable_by_students: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    selectable_by_teachers: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deactivated_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
