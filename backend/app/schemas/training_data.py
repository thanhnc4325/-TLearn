"""Request schemas for the (feature-flagged) training-data HTTP API. camelCase on the wire."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import Field

from app.models.enums import (
    TeacherTaskKind,
    TrainingReviewDecision,
    TrainingTaskType,
)
from app.schemas.common import CamelModel


class ExternalImportCreate(CamelModel):
    name: str = Field(min_length=1, max_length=255)
    provider: str = Field(min_length=1, max_length=255)
    dataset_version: str = Field(min_length=1, max_length=100)
    language: str = Field(min_length=2, max_length=16)
    intended_task: TrainingTaskType
    description: str | None = Field(default=None, max_length=4000)
    source_reference: str | None = Field(default=None, max_length=1024)


class LicenseReviewRequest(CamelModel):
    license_name: str = Field(min_length=1, max_length=255)
    usage_rights: str = Field(min_length=1, max_length=4000)
    legal_basis: str | None = Field(default=None, max_length=4000)
    confirmed: bool  # must be sent explicitly; there is no default


class RejectRequest(CamelModel):
    reason: str = Field(min_length=1, max_length=2000)


class TeacherTaskCreate(CamelModel):
    title: str = Field(min_length=1, max_length=255)
    instructions: str = Field(min_length=1, max_length=8000)
    task_kind: TeacherTaskKind
    language: str = Field(min_length=2, max_length=16)
    training_task_type: TrainingTaskType
    required_recordings: int = Field(ge=1, le=500)
    reference_text: str | None = Field(default=None, max_length=8000)
    difficulty: str | None = Field(default=None, max_length=32)
    evaluation_requirements: str | None = Field(default=None, max_length=4000)
    deadline: datetime | None = None


class AssignRequest(CamelModel):
    teacher_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)
    group_label: str | None = Field(default=None, max_length=100)


class WithdrawRequest(CamelModel):
    teacher_id: uuid.UUID


class SampleDecisionRequest(CamelModel):
    decision: Literal["approved", "rejected", "needs_correction"]
    reason: str | None = Field(default=None, max_length=2000)

    def as_enum(self) -> TrainingReviewDecision:
        return TrainingReviewDecision(self.decision)


class RevisionRequest(CamelModel):
    corrected_transcript: str | None = Field(default=None, max_length=8000)
    scores: dict[str, float] | None = None
    comment: str | None = Field(default=None, max_length=4000)
    independent: bool = False


class AnnotationRequest(CamelModel):
    kind: Literal["note", "ai_wrong", "pronunciation_label", "dialogue_evaluation_label", "assessment"]
    payload: dict


class DatasetCreate(CamelModel):
    name: str = Field(min_length=1, max_length=255)
    task_type: TrainingTaskType
    description: str | None = Field(default=None, max_length=4000)


class MembersRequest(CamelModel):
    sample_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)


class LockRequest(CamelModel):
    seed: int = Field(ge=0, le=2**31 - 1)
    train: float = Field(default=0.8, ge=0, le=1)
    validation: float = Field(default=0.1, ge=0, le=1)
    test: float = Field(default=0.1, ge=0, le=1)


class ExclusionRequest(CamelModel):
    kind: Literal["sample_id", "audio_sha256", "source_group"]
    value: str = Field(min_length=1, max_length=255)
    reason: str = Field(min_length=1, max_length=2000)


class LabelingConsentRequest(CamelModel):
    """The Teacher confirms the exact version AND the SHA-256 of the participation text that was shown (E2E 2026-12-09)."""

    acknowledged: bool
    version: str = Field(min_length=1, max_length=50)
    sha256: str = Field(min_length=64, max_length=64)


class ConsentRequest(CamelModel):
    """The student confirms the exact version AND the SHA-256 of the text that was shown (Master 4.2)."""

    acknowledged: bool
    policy_version: str = Field(min_length=1, max_length=50)
    policy_sha256: str = Field(min_length=64, max_length=64)


class ParticipationRequest(CamelModel):
    """The student's standing decision (first login / settings): the exact policy version AND SHA-256 that were shown."""

    acknowledged: bool
    policy_version: str = Field(min_length=1, max_length=50)
    policy_sha256: str = Field(min_length=64, max_length=64)
    source: str = Field(default="settings", max_length=32)


class ParticipationDeclineRequest(CamelModel):
    source: str = Field(default="first_login", max_length=32)


class RejectRequest(CamelModel):
    reason: str = Field(min_length=1, max_length=2000)


class IngestRequest(CamelModel):
    version_id: uuid.UUID


class PolicyDraftRequest(CamelModel):
    audience: str = Field(min_length=1, max_length=8)
    version: str = Field(min_length=1, max_length=50)
    title: str = Field(min_length=1, max_length=255)
    text: str = Field(min_length=1, max_length=60000)


class PolicyFromProposalRequest(CamelModel):
    audience: str = Field(min_length=1, max_length=8)
    version: str = Field(min_length=1, max_length=50)


class PolicyEditRequest(CamelModel):
    title: str = Field(min_length=1, max_length=255)
    text: str = Field(min_length=1, max_length=60000)


class PolicyApproveRequest(CamelModel):
    """Every field is mandatory and typed by the approving Admin: the exact version, the exact SHA-256 shown next to the text, a reason and the legal/privacy review reference."""

    confirm_version: str = Field(min_length=1, max_length=50)
    confirm_sha256: str = Field(min_length=1, max_length=64)
    reason: str = Field(min_length=1, max_length=2000)
    legal_review_reference: str = Field(min_length=1, max_length=500)


class PolicyRevokeRequest(CamelModel):
    reason: str = Field(min_length=1, max_length=2000)


class AdultAttestationRequest(CamelModel):
    user_id: uuid.UUID
    status: str = Field(min_length=1, max_length=8)
    basis: str = Field(min_length=1, max_length=40)
    note: str | None = Field(default=None, max_length=1000)
    method: str | None = Field(default=None, max_length=40)          # Round 14: required for `adult` (closed list)
    evidence_ref: str | None = Field(default=None, max_length=80)    # opaque reference to evidence kept outside the system


class GoldConfigProposal(CamelModel):
    version: str = Field(min_length=1, max_length=40)
    criteria: dict
    note: str | None = Field(default=None, max_length=2000)


class GoldConfigDecision(CamelModel):
    decision: Literal["approved", "revoked"]
    reason: str = Field(min_length=1, max_length=2000)
    authorization_ref: str | None = Field(default=None, max_length=200)


class AdjudicationRequest(CamelModel):
    scores: dict[str, float]
    corrected_transcript: str | None = Field(default=None, max_length=8000)
    rationale: str = Field(min_length=1, max_length=4000)


class ErasureRequest(CamelModel):
    reason: str = Field(min_length=1, max_length=2000)
