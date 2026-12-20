"""Request schemas for the (feature-flagged) Model Registry admin API."""

import uuid

from pydantic import Field

from app.models.enums import (
    AiFallbackPolicy,
    AiModelOrigin,
    AiModelStatus,
    AiModelType,
    AiResolutionMode,
    AiTask,
)
from app.schemas.common import CamelModel


class RegisterVersionRequest(CamelModel):
    model_key: str = Field(min_length=1, max_length=100, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    display_name: str = Field(min_length=1, max_length=255)
    model_type: AiModelType
    version_label: str = Field(min_length=1, max_length=100)
    origin: AiModelOrigin
    artifact_ref: str = Field(min_length=1, max_length=512)
    tasks: list[AiTask] = Field(min_length=1)
    artifact_digest: str | None = Field(default=None, max_length=128)
    config: dict | None = None
    base_model_key: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=2000)


class TransitionRequest(CamelModel):
    to_status: AiModelStatus
    reason: str | None = Field(default=None, max_length=2000)
    evaluation_run_id: uuid.UUID | None = None
    run_verdict_pass: bool = False
    run_reviewer_confirmed: bool = False


class CreateBindingRequest(CamelModel):
    task: AiTask
    version_id: uuid.UUID
    selectable_by_students: bool = False
    selectable_by_teachers: bool = False
    reason: str | None = Field(default=None, max_length=2000)


class DeactivateBindingRequest(CamelModel):
    reason: str = Field(min_length=1, max_length=2000)


class AudienceRequest(CamelModel):
    selectable_by_students: bool
    selectable_by_teachers: bool
    reason: str | None = Field(default=None, max_length=2000)


class RecommendedRequest(CamelModel):
    binding_id: uuid.UUID
    reason: str = Field(min_length=1, max_length=2000)


class ResolutionModeRequest(CamelModel):
    mode: AiResolutionMode
    reason: str = Field(min_length=1, max_length=2000)


class FallbackRequest(CamelModel):
    policy: AiFallbackPolicy
    fallback_version_id: uuid.UUID | None = None
    reason: str = Field(min_length=1, max_length=2000)
