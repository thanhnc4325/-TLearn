"""AI training core ORM models (7-day AI sprint, Day 2). Mirrors migration i0e5f7a9c1d3.
Text datasets for the speaking-rubric scorer, training jobs/events, evaluation runs and
per-request speaking evaluation runs. DB triggers enforce immutability; services enforce workflow."""
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDPKMixin


def _now() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=text("now()"), nullable=False)


def _user_fk() -> Mapped[uuid.UUID | None]:
    return mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)


class AiDataset(UUIDPKMixin, Base):
    __tablename__ = "ai_datasets"
    name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    task: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[uuid.UUID | None] = _user_fk()
    created_at: Mapped[datetime] = _now()


class AiDatasetVersion(UUIDPKMixin, Base):
    __tablename__ = "ai_dataset_versions"
    __table_args__ = (UniqueConstraint("dataset_id", "version_no", name="uq_ai_dataset_versions_no"),)
    dataset_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("ai_datasets.id", ondelete="RESTRICT"), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    seed: Mapped[int | None] = mapped_column(Integer)
    split_ratios: Mapped[dict | None] = mapped_column(JSONB)
    item_count: Mapped[int | None] = mapped_column(Integer)
    content_sha256: Mapped[str | None] = mapped_column(String(64))
    manifest: Mapped[dict | None] = mapped_column(JSONB)
    validation: Mapped[dict | None] = mapped_column(JSONB)
    created_by: Mapped[uuid.UUID | None] = _user_fk()
    created_at: Mapped[datetime] = _now()
    validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AiDatasetItem(UUIDPKMixin, Base):
    __tablename__ = "ai_dataset_items"
    __table_args__ = (UniqueConstraint("version_id", "item_sha256", name="uq_ai_dataset_items_sha"),)
    version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("ai_dataset_versions.id", ondelete="RESTRICT"), nullable=False)
    source_group: Mapped[str] = mapped_column(String(255), nullable=False)
    topic: Mapped[str] = mapped_column(Text, nullable=False)
    transcript: Mapped[str] = mapped_column(Text, nullable=False)
    level_hint: Mapped[str | None] = mapped_column(String(16))
    label: Mapped[dict] = mapped_column(JSONB, nullable=False)
    label_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    label_source: Mapped[str] = mapped_column(String(255), nullable=False)
    synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    split: Mapped[str | None] = mapped_column(String(8))
    item_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = _now()


class AiTrainingJob(UUIDPKMixin, Base):
    __tablename__ = "ai_training_jobs"
    dataset_version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("ai_dataset_versions.id", ondelete="RESTRICT"), nullable=False)
    dataset_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    base_model_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    base_model_revision: Mapped[str] = mapped_column(String(64), nullable=False)
    method: Mapped[str] = mapped_column(String(16), nullable=False, default="lora")
    config: Mapped[dict] = mapped_column(JSONB, nullable=False)
    config_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    seed: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    requested_by: Mapped[uuid.UUID | None] = _user_fk()
    created_at: Mapped[datetime] = _now()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_reason: Mapped[str | None] = mapped_column(Text)
    env_snapshot: Mapped[dict | None] = mapped_column(JSONB)
    artifact_dir: Mapped[str | None] = mapped_column(String(512))
    artifact_sha256: Mapped[str | None] = mapped_column(String(64))
    metrics: Mapped[dict | None] = mapped_column(JSONB)
    # lineage (migration j1f6a8b0d2e4): a child job continues a finished parent from a verified checkpoint
    parent_job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("ai_training_jobs.id", ondelete="RESTRICT"))
    resume_from_step: Mapped[int | None] = mapped_column(Integer)
    resume_checkpoint_sha256: Mapped[str | None] = mapped_column(String(64))


class AiTrainingEvent(Base):
    __tablename__ = "ai_training_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("ai_training_jobs.id", ondelete="RESTRICT"), nullable=False)
    ts: Mapped[datetime] = _now()
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    step: Mapped[int | None] = mapped_column(Integer)
    epoch: Mapped[float | None] = mapped_column(Float)
    loss: Mapped[float | None] = mapped_column(Float)
    lr: Mapped[float | None] = mapped_column(Float)
    grad_norm: Mapped[float | None] = mapped_column(Float)
    gpu_mem_mb: Mapped[int | None] = mapped_column(Integer)
    gpu_util_pct: Mapped[int | None] = mapped_column(Integer)
    gpu_temp_c: Mapped[int | None] = mapped_column(Integer)
    message: Mapped[str | None] = mapped_column(Text)


class AiEvaluationRun(UUIDPKMixin, Base):
    __tablename__ = "ai_evaluation_runs"
    model_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("ai_model_versions.id", ondelete="RESTRICT"))
    subject_ref: Mapped[str] = mapped_column(String(512), nullable=False)
    subject_digest: Mapped[str] = mapped_column(String(128), nullable=False)
    is_baseline: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    dataset_version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("ai_dataset_versions.id", ondelete="RESTRICT"), nullable=False)
    split: Mapped[str] = mapped_column(String(8), nullable=False)
    eval_config: Mapped[dict] = mapped_column(JSONB, nullable=False)
    eval_config_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    temperature: Mapped[float | None] = mapped_column(Float)
    seed: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="in_progress")
    item_count: Mapped[int | None] = mapped_column(Integer)
    metrics: Mapped[dict | None] = mapped_column(JSONB)
    label_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    artifact_digest_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Day-5 (M-1): exact identity of the evaluated version (ai_model_versions.fingerprint) and the result; the DB checks both at approval time
    model_fingerprint: Mapped[str | None] = mapped_column(String(64))
    verdict: Mapped[str | None] = mapped_column(String(16))
    evaluator_user_id: Mapped[uuid.UUID | None] = _user_fk()
    started_at: Mapped[datetime] = _now()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_seconds: Mapped[float | None] = mapped_column(Float)
    notes: Mapped[str | None] = mapped_column(Text)


class SpeakingEvaluationRun(UUIDPKMixin, Base):
    __tablename__ = "speaking_evaluation_runs"
    submission_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("speaking_submissions.id", ondelete="RESTRICT"), nullable=False)
    user_id: Mapped[uuid.UUID | None] = _user_fk()
    requested_model_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("ai_model_versions.id", ondelete="RESTRICT"))
    actual_model_ref: Mapped[str | None] = mapped_column(String(512))
    actual_model_digest: Mapped[str | None] = mapped_column(String(128))
    actual_model_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("ai_model_versions.id", ondelete="RESTRICT"))
    fallback_used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Day-5 (M-2): the serving decision, frozen from INSERT by a DB trigger (requested side) / set once (actual side)
    model_option_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("ai_model_task_bindings.public_option_id", ondelete="RESTRICT"))
    prompt_profile: Mapped[str | None] = mapped_column(String(32))
    prompt_hash: Mapped[str | None] = mapped_column(String(64))
    serialization_version: Mapped[str | None] = mapped_column(String(32))
    schema_hash: Mapped[str | None] = mapped_column(String(64))
    generation_options: Mapped[dict | None] = mapped_column(JSONB)
    fallback_reason: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="in_progress")
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
