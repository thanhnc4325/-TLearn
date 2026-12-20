"""Synthetic gold-label workflow tables (migration t2p6l8n0i2k4). Developer-made TTS recordings only; datasets are `synthetic_research`, never production gold."""
import uuid
from datetime import datetime

from sqlalchemy import Integer, DateTime, ForeignKey, Numeric, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

_NOW = text("now()")
_UUID = text("gen_random_uuid()")


def _ts() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=_NOW, nullable=False)


class SyntheticGoldItem(Base):
    __tablename__ = "synthetic_gold_items"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=_UUID)
    batch: Mapped[str] = mapped_column(String(64), nullable=False)
    cefr_level: Mapped[str] = mapped_column(String(2), nullable=False)
    topic: Mapped[str] = mapped_column(String(255), nullable=False)
    script_group: Mapped[str] = mapped_column(String(120), nullable=False)
    reference_transcript: Mapped[str] = mapped_column(Text, nullable=False)
    audio_ref: Mapped[str] = mapped_column(String(512), nullable=False)
    audio_sha256: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    voice: Mapped[str] = mapped_column(String(80), nullable=False)
    design_intent: Mapped[dict] = mapped_column(JSONB, nullable=False)  # HIDDEN from labelers
    provenance: Mapped[str] = mapped_column(String(30), nullable=False, server_default="synthetic_tts")
    created_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = _ts()
    rejected_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finalised_scores: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    usage_restriction: Mapped[str] = mapped_column(String(24), nullable=False, server_default="research")


class SyntheticGoldAnnotation(Base):
    __tablename__ = "synthetic_gold_annotations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=_UUID)
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("synthetic_gold_items.id", ondelete="RESTRICT"), nullable=False)
    annotator_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    round: Mapped[str] = mapped_column(String(16), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    content: Mapped[float] = mapped_column(Numeric(4, 1), nullable=False)
    grammar: Mapped[float] = mapped_column(Numeric(4, 1), nullable=False)
    vocabulary: Mapped[float] = mapped_column(Numeric(4, 1), nullable=False)
    fluency: Mapped[float] = mapped_column(Numeric(4, 1), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    rubric_version: Mapped[str] = mapped_column(String(32), nullable=False, server_default="speaking_eval_v1")
    created_at: Mapped[datetime] = _ts()


class SyntheticGoldDatasetVersion(Base):
    __tablename__ = "synthetic_gold_dataset_versions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=_UUID)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="draft")
    label_kind: Mapped[str] = mapped_column(String(30), nullable=False, server_default="synthetic_research")
    seed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ratios: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    content_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = _ts()
    locked_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SyntheticGoldDatasetMember(Base):
    __tablename__ = "synthetic_gold_dataset_members"

    version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("synthetic_gold_dataset_versions.id", ondelete="RESTRICT"), primary_key=True)
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("synthetic_gold_items.id", ondelete="RESTRICT"), primary_key=True)
    split: Mapped[str | None] = mapped_column(String(12), nullable=True)
    final_scores: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _ts()


class SyntheticGoldAnnotatorRegistry(Base):
    """Append-only Admin attestation: is this account a real human annotator or a scripted demo identity (latest row wins)."""

    __tablename__ = "synthetic_gold_annotator_registry"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=_UUID)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    declared_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False)
    declared_at: Mapped[datetime] = _ts()


class SyntheticGoldAudit(Base):
    """Append-only workflow audit trail."""

    __tablename__ = "synthetic_gold_audit"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=_UUID)
    at: Mapped[datetime] = _ts()
    actor_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(16), nullable=False)
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    item_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("synthetic_gold_items.id", ondelete="RESTRICT"), nullable=True)
    version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("synthetic_gold_dataset_versions.id", ondelete="RESTRICT"), nullable=True)
    detail: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")


class SyntheticGoldAssignment(Base):
    """Append-only Admin assignment of an item to an attested human teacher (latest row per item+teacher wins)."""

    __tablename__ = "synthetic_gold_assignments"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=_UUID)
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("synthetic_gold_items.id", ondelete="RESTRICT"), nullable=False)
    teacher_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    action: Mapped[str] = mapped_column(String(10), nullable=False)
    assigned_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = _ts()


class SyntheticGoldGuideAck(Base):
    __tablename__ = "synthetic_gold_guide_acks"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=_UUID)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    guide_version: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = _ts()


class SyntheticGoldSkip(Base):
    """A teacher's "I cannot assess this reliably" declaration (never a label)."""

    __tablename__ = "synthetic_gold_skips"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=_UUID)
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("synthetic_gold_items.id", ondelete="RESTRICT"), nullable=False)
    teacher_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = _ts()
