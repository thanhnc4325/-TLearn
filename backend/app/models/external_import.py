"""External Dataset Import (DS-2) -- an independent, first-class training-data source.

An import is NEVER automatically approved: it goes uploaded -> validating -> validated ->
(Admin license review) -> approved/rejected. Only on approval do its valid records become
`training_samples` (source_type=EXTERNAL). Files and records are immutable provenance; the
migration's triggers re-enforce this in the database.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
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
    ExternalFileKind,
    ExternalImportStatus,
    ExternalRecordStatus,
    TrainingTaskType,
)

_NOW = text("now()")


class ExternalDatasetImport(UUIDPKMixin, Base):
    __tablename__ = "external_dataset_imports"
    __table_args__ = (UniqueConstraint("name", "dataset_version", name="uq_external_imports_name_version"),)

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider: Mapped[str] = mapped_column(String(255), nullable=False)
    source_reference: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    dataset_version: Mapped[str] = mapped_column(String(100), nullable=False)
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    intended_task: Mapped[TrainingTaskType] = mapped_column(
        pg_enum(TrainingTaskType, "training_task_type"), nullable=False
    )
    # ---- license / rights: filled and CONFIRMED by an Admin before approval is possible ----
    license_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    usage_rights: Mapped[str | None] = mapped_column(Text, nullable=True)
    legal_basis: Mapped[str | None] = mapped_column(Text, nullable=True)
    license_reviewed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[ExternalImportStatus] = mapped_column(
        pg_enum(ExternalImportStatus, "external_import_status"), nullable=False,
        default=ExternalImportStatus.UPLOADED,
    )
    package_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    stats: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    validation_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW, nullable=False)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class ExternalDatasetFile(UUIDPKMixin, Base):
    """Immutable per-file provenance (hash, size, probed audio facts)."""

    __tablename__ = "external_dataset_files"
    __table_args__ = (
        UniqueConstraint("import_id", "relative_path", name="uq_external_files_path"),
        Index("ix_external_files_sha", "sha256"),
    )

    import_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("external_dataset_imports.id", ondelete="RESTRICT"), nullable=False
    )
    relative_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    kind: Mapped[ExternalFileKind] = mapped_column(
        pg_enum(ExternalFileKind, "external_file_kind"), nullable=False
    )
    file_format: Mapped[str] = mapped_column(String(16), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    sample_rate: Mapped[int | None] = mapped_column(Integer, nullable=True)
    channels: Mapped[int | None] = mapped_column(Integer, nullable=True)
    valid: Mapped[bool] = mapped_column(Boolean, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW, nullable=False)


class ExternalDatasetRecord(UUIDPKMixin, Base):
    """One annotation record with its validation outcome. Immutable except that `sample_id` is
    set exactly once when the Admin approves the import."""

    __tablename__ = "external_dataset_records"
    __table_args__ = (
        UniqueConstraint("import_id", "record_index", name="uq_external_records_index"),
        Index("ix_external_records_status", "import_id", "status"),
    )

    import_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("external_dataset_imports.id", ondelete="RESTRICT"), nullable=False
    )
    record_index: Mapped[int] = mapped_column(Integer, nullable=False)
    source_file: Mapped[str] = mapped_column(String(1024), nullable=False)
    audio_relative_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    audio_file_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("external_dataset_files.id", ondelete="RESTRICT"), nullable=True
    )
    transcript: Mapped[str | None] = mapped_column(Text, nullable=True)
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    speaker_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    labels: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # scores / phoneme / dialogue payloads
    status: Mapped[ExternalRecordStatus] = mapped_column(
        pg_enum(ExternalRecordStatus, "external_record_status"), nullable=False
    )
    errors: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    sample_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("training_samples.id", ondelete="RESTRICT"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW, nullable=False)
