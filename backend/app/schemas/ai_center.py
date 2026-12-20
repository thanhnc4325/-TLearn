"""Request bodies of the Admin AI Center API. Every model forbids unknown fields; free text is bounded; ids are UUIDs (path/body), never file paths."""
import re
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateTrainingJobRequest(_Strict):
    dataset_version_id: uuid.UUID
    config: dict[str, Any] | None = None          # validated against the shared whitelist (train_config.validate_config); unknown keys are rejected
    expected_config_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")   # optional guard: refuse when the validated config hashes differently
    reason: str = Field(min_length=5, max_length=500)


class ResumeTrainingJobRequest(_Strict):
    step: int | None = Field(default=None, ge=1, le=100000)   # a checkpoint step recorded in the parent's events; default = the latest recorded one
    reason: str = Field(min_length=5, max_length=500)


class CancelRequest(_Strict):
    reason: str = Field(min_length=5, max_length=500)


class CreateEvaluationRequest(_Strict):
    candidate_version_id: uuid.UUID
    baseline_version_id: uuid.UUID
    dataset_version_id: uuid.UUID
    split: str = Field(default="val", pattern="^(val|test)$")
    seed: int = Field(default=42, ge=0, le=2**31 - 1)
    reason: str = Field(min_length=5, max_length=500)


class ApproveModelRequest(_Strict):
    expected_fingerprint: str = Field(pattern="^[0-9a-f]{64}$")      # the identity the Admin reviewed: a different artifact/config makes the approval fail
    expected_artifact_digest: str | None = Field(default=None, max_length=128)
    evaluation_run_id: uuid.UUID
    reason: str = Field(min_length=5, max_length=500)


class RejectModelRequest(_Strict):
    expected_fingerprint: str = Field(pattern="^[0-9a-f]{64}$")
    reason: str = Field(min_length=5, max_length=500)


# ---- dataset creation workflow (metadata only: no records, no audio, no transcripts are accepted here)
RUBRIC_MAX = {"content": 40.0, "grammar": 25.0, "vocabulary": 20.0, "fluency": 15.0}
DATASET_NAME = re.compile(r"^[a-z0-9][a-z0-9_\-]{2,63}$")


class SourceDeclaration(_Strict):
    """Where the records will come from. Gold / teacher / student-origin data is not declarable here (Gold lifecycle is pending; personal data is never accepted)."""
    origin: Literal["synthetic_generated", "baseline_pseudo_labels"]
    description: str = Field(min_length=5, max_length=500)
    contains_personal_data: bool = False
    license: str | None = Field(default=None, max_length=100)
    expected_records: int | None = Field(default=None, ge=0, le=1_000_000)


class SchemaDeclaration(_Strict):
    """The record schema the loader must satisfy. Only the existing speaking rubric (40/25/20/15) with silver labels is supported."""
    record_schema: Literal["speaking_rubric_v1"] = "speaking_rubric_v1"
    label_kind: Literal["silver"] = "silver"
    categories: dict[str, float] = Field(default_factory=lambda: dict(RUBRIC_MAX))

    @field_validator("categories")
    @classmethod
    def _categories_are_the_rubric(cls, v: dict[str, float]) -> dict[str, float]:
        if {k: float(x) for k, x in v.items()} != RUBRIC_MAX:
            raise ValueError("categories must be exactly content 40, grammar 25, vocabulary 20, fluency 15")
        return v


class CreateDatasetRequest(_Strict):
    name: str
    description: str = Field(default="", max_length=1000)
    task: Literal["speaking_rubric_scoring"] = "speaking_rubric_scoring"
    kind: Literal["synthetic_silver"] = "synthetic_silver"
    source: SourceDeclaration
    data_schema: SchemaDeclaration = Field(default_factory=SchemaDeclaration)
    reason: str = Field(min_length=5, max_length=500)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not DATASET_NAME.match(v):
            raise ValueError("name must be 3-64 chars of a-z, 0-9, '_' or '-', starting with a letter or digit")
        return v


class CreateDatasetVersionRequest(_Strict):
    source: SourceDeclaration
    data_schema: SchemaDeclaration | None = None     # default: copy the previous version's schema declaration
    reason: str = Field(min_length=5, max_length=500)


class UpdateDeclarationRequest(_Strict):
    source: SourceDeclaration
    data_schema: SchemaDeclaration = Field(default_factory=SchemaDeclaration)
    reason: str = Field(min_length=5, max_length=500)
