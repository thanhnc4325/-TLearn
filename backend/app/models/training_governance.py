"""Master 4.2 consent governance tables (migration q8m3i5k7f9h1). Policy versions, their event log, adult attestations, staff consent, audio deletions and dataset-version replacements.
All append-only except the policy table, whose lifecycle is guarded by a database trigger (approved text immutable, forward-only status)."""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Identity, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, pg_enum
from app.models.enums import TrainingConsentStatus

_NOW = text("now()")


def _ts() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=_NOW, nullable=False)


class ConsentPolicyVersion(Base):
    __tablename__ = "training_consent_policy_versions"

    audience: Mapped[str] = mapped_column(String(8), primary_key=True)  # 'student' | 'staff'
    version: Mapped[str] = mapped_column(String(50), primary_key=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    text_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="draft", server_default="draft")
    created_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = _ts()
    approved_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approval_reason: Mapped[str | None] = mapped_column(Text)
    legal_review_reference: Mapped[str | None] = mapped_column(Text)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoke_reason: Mapped[str | None] = mapped_column(Text)


class ConsentPolicyEvent(Base):
    __tablename__ = "training_consent_policy_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    ts: Mapped[datetime] = _ts()
    audience: Mapped[str] = mapped_column(String(8), nullable=False)
    version: Mapped[str] = mapped_column(String(50), nullable=False)
    event_type: Mapped[str] = mapped_column(String(20), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    detail: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))


class AdultAttestation(Base):
    __tablename__ = "training_adult_attestations"

    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    status: Mapped[str] = mapped_column(String(8), nullable=False)  # adult | minor | unknown
    basis: Mapped[str] = mapped_column(String(40), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    method: Mapped[str | None] = mapped_column(String(40))          # Round 14: closed list (database CHECK); required for `adult`
    evidence_ref: Mapped[str | None] = mapped_column(String(80))    # opaque reference to evidence kept OUTSIDE the system (never a document)
    set_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = _ts()


class StaffConsent(Base):
    __tablename__ = "training_staff_consents"

    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(50), nullable=False)
    policy_text_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[TrainingConsentStatus] = mapped_column(pg_enum(TrainingConsentStatus, "training_consent_status"), nullable=False)
    created_at: Mapped[datetime] = _ts()


class AudioDeletion(Base):
    __tablename__ = "training_audio_deletions"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    sample_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("training_samples.id", ondelete="RESTRICT"), nullable=False)
    audio_ref: Mapped[str] = mapped_column(Text, nullable=False)
    audio_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str] = mapped_column(String(20), nullable=False)  # retention | erasure_request
    outcome: Mapped[str] = mapped_column(String(10), nullable=False)  # deleted | missing | failed
    detail: Mapped[str | None] = mapped_column(Text)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _ts()


class DatasetVersionReplacement(Base):
    __tablename__ = "training_dataset_version_replacements"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    old_version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("training_dataset_versions.id", ondelete="RESTRICT"), nullable=False)
    new_version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("training_dataset_versions.id", ondelete="RESTRICT"), nullable=False, unique=True)
    reason: Mapped[str] = mapped_column(String(40), nullable=False)
    blockers: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    created_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = _ts()


class TrainingParticipation(Base):
    """Final integration round: the student's STANDING decision (first login / settings). Append-only; the latest row is the current state. Not the per-recording consent."""

    __tablename__ = "training_participation"

    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    status: Mapped[TrainingConsentStatus] = mapped_column(pg_enum(TrainingConsentStatus, "training_consent_status"), nullable=False)  # granted | declined | withdrawn
    policy_version: Mapped[str] = mapped_column(String(50), nullable=False)
    policy_text_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)  # first_login | settings | student_speaking_entry (migration m3d6f8h0j2l4)
    created_at: Mapped[datetime] = _ts()


class SubmissionEvent(Base):
    """Append-only audit of system / reviewer decisions about a training submission (automatic submission, exclusion reason codes, dataset ingestion). Written by the application."""

    __tablename__ = "training_submission_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    source_record_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    sample_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("training_samples.id", ondelete="RESTRICT"))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"))
    actor_kind: Mapped[str] = mapped_column(String(10), nullable=False)  # student | teacher | admin | system
    detail: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = _ts()


class UserConsent(Base):
    """Login consents (migration s1o5k7m9h1j3). Append-only; the latest row per (user, consent_type) is the current state."""

    __tablename__ = "user_consents"

    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    consent_type: Mapped[str] = mapped_column(String(30), nullable=False)  # service_processing | ai_training
    status: Mapped[str] = mapped_column(String(20), nullable=False)  # granted | withdrawn
    document_version: Mapped[str] = mapped_column(String(50), nullable=False)
    document_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)  # login | register | settings | reconsent
    withdrawal_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = _ts()
