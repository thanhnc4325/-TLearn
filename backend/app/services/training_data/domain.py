"""Training-data domain rules (pure, no I/O) for the three independent sources.

STUDENT  -> TEACHER REVIEW -> ADMIN APPROVAL
TEACHER  -> TEACHER REVIEW -> ADMIN APPROVAL      (recording made against an Admin-assigned task)
EXTERNAL -> ADMIN VALIDATION/APPROVAL             (dataset-level validation happens upstream)

The same invariants are re-enforced by PostgreSQL triggers (see the migration).
"""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field

from app.models.enums import (
    TrainingSampleStatus,
    TrainingSourceType,
    TrainingSplit,
    TrainingTaskType,
)
from app.services.evaluation.rubric import DIMENSIONS

S = TrainingSampleStatus
T = TrainingTaskType


class DomainError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ---- sample state machine ---------------------------------------------------------------------

INITIAL_STATUS = {
    TrainingSourceType.STUDENT: S.PENDING_TEACHER_REVIEW,
    TrainingSourceType.TEACHER: S.PENDING_TEACHER_REVIEW,
    TrainingSourceType.EXTERNAL: S.PENDING_ADMIN,
}

# (from, to) -> actor allowed to perform it
TRANSITIONS: dict[tuple[TrainingSampleStatus, TrainingSampleStatus], str] = {
    (S.PENDING_TEACHER_REVIEW, S.PENDING_ADMIN): "teacher",
    (S.PENDING_TEACHER_REVIEW, S.REJECTED): "teacher",      # final integration round: a teacher can decline an unsuitable recording (reason required)
    (S.PENDING_ADMIN, S.APPROVED): "admin",
    (S.PENDING_ADMIN, S.REJECTED): "admin",
    (S.PENDING_ADMIN, S.NEEDS_CORRECTION): "admin",
    (S.NEEDS_CORRECTION, S.PENDING_TEACHER_REVIEW): "teacher",
    (S.PENDING_TEACHER_REVIEW, S.WITHDRAWN): "system",
    (S.PENDING_ADMIN, S.WITHDRAWN): "system",
    (S.NEEDS_CORRECTION, S.WITHDRAWN): "system",
    (S.APPROVED, S.WITHDRAWN): "system",
}
REASON_REQUIRED = {S.REJECTED, S.NEEDS_CORRECTION}


@dataclass
class SampleFacts:
    source_type: TrainingSourceType
    task_type: TrainingTaskType
    status: TrainingSampleStatus
    consent_granted: bool = False  # only meaningful for STUDENT
    has_verified_transcript: bool = False  # a reviewer revision exists
    has_complete_independent_scores: bool = False  # all rubric dimensions, recorded before AI reveal
    teacher_submitted: bool = False  # a teacher 'submitted' review exists
    has_audio: bool = True
    context: dict | None = None
    annotation_kinds: frozenset[str] = frozenset()
    external_transcript_verified: bool = False


def check_sample_transition(
    facts: SampleFacts, to_status: TrainingSampleStatus, *, actor: str, reason: str | None = None
) -> None:
    key = (facts.status, to_status)
    allowed_actor = TRANSITIONS.get(key)
    if allowed_actor is None:
        raise DomainError("transition_forbidden", f"{facts.status.value} -> {to_status.value} is not allowed")
    if actor != allowed_actor:
        raise DomainError("wrong_actor", f"only {allowed_actor} may perform this transition")
    if to_status in REASON_REQUIRED and not (reason and reason.strip()):
        raise DomainError("reason_required", "a reason is required")

    if facts.source_type == TrainingSourceType.STUDENT and to_status != S.WITHDRAWN:
        if not facts.consent_granted:
            raise DomainError("consent_required", "no effective student consent for this recording")

    if (facts.status, to_status) == (S.PENDING_TEACHER_REVIEW, S.PENDING_ADMIN):
        if facts.source_type == TrainingSourceType.EXTERNAL:
            raise DomainError("transition_forbidden", "external samples have no teacher review stage")
        if not facts.has_verified_transcript:
            raise DomainError("transcript_review_required", "teacher must verify/correct the transcript first")
        if facts.task_type == T.SPEAKING_SCORING and not facts.has_complete_independent_scores:
            raise DomainError(
                "independent_scores_required",
                "complete independent scores (recorded before the AI result was shown) are required",
            )

    if (facts.status, to_status) == (S.PENDING_ADMIN, S.APPROVED):
        if facts.source_type != TrainingSourceType.EXTERNAL and not facts.teacher_submitted:
            raise DomainError("teacher_review_required", "no teacher submission to approve")
        missing = compatibility_gaps(facts)
        if missing:
            raise DomainError("incompatible_with_task", "missing for task: " + ", ".join(missing))


def compatibility_gaps(facts: SampleFacts) -> list[str]:
    """What this sample still lacks to be valid for its task_type. Never inferred across tasks:
    a sample valid for ASR is NOT thereby valid for speaking scoring."""
    gaps: list[str] = []
    if not facts.has_audio:
        gaps.append("audio")
    transcript_ok = facts.has_verified_transcript or facts.external_transcript_verified
    if facts.task_type == T.ASR:
        if not transcript_ok:
            gaps.append("verified_transcript")
    elif facts.task_type == T.SPEAKING_SCORING:
        if not transcript_ok:
            gaps.append("verified_transcript")
        if facts.source_type != TrainingSourceType.EXTERNAL and not facts.has_complete_independent_scores:
            gaps.append("independent_reference_scores")
        if facts.source_type == TrainingSourceType.EXTERNAL and not facts.has_complete_independent_scores:
            gaps.append("reference_scores")
    elif facts.task_type == T.PRONUNCIATION:
        if "pronunciation_label" not in facts.annotation_kinds:
            gaps.append("pronunciation_labels")
        if not (facts.context or {}).get("reference_text"):
            gaps.append("reference_text")
    elif facts.task_type == T.DIALOGUE_EVALUATION:
        if not (facts.context or {}).get("dialogue"):
            gaps.append("dialogue_context")
        if "dialogue_evaluation_label" not in facts.annotation_kinds:
            gaps.append("human_evaluation_labels")
    return gaps


# ---- splits & fingerprints -------------------------------------------------------------------------

DEFAULT_RATIOS = {"train": 0.8, "validation": 0.1, "test": 0.1}


def _unit_interval(seed: int, group: str) -> float:
    h = hashlib.sha256(f"{seed}:{group}".encode("utf-8")).hexdigest()
    return int(h[:12], 16) / float(16**12)


def assign_splits(
    members: Sequence[tuple[str, str]], *, ratios: dict[str, float], seed: int
) -> dict[str, TrainingSplit]:
    """members: (sample_id, source_group). Deterministic and GROUP-SAFE: every sample of one
    source_group lands in the same split (no speaker/dataset leakage across train/val/test).
    Raises if a requested split ends up empty rather than hiding it."""
    if abs(sum(ratios.values()) - 1.0) > 1e-9 or set(ratios) - {"train", "validation", "test"}:
        raise DomainError("bad_ratios", "ratios must be train/validation/test and sum to 1")
    order = [TrainingSplit.TRAIN, TrainingSplit.VALIDATION, TrainingSplit.TEST]
    bounds, acc = [], 0.0
    for sp in order:
        acc += ratios.get(sp.value, 0.0)
        bounds.append((acc, sp))

    def pick(group: str) -> TrainingSplit:
        u = _unit_interval(seed, group)
        for upper, sp in bounds:
            if u < upper:
                return sp
        return TrainingSplit.TRAIN

    group_split = {g: pick(g) for g in sorted({g for _, g in members})}
    result = {sid: group_split[g] for sid, g in members}
    for sp in order:
        if ratios.get(sp.value, 0.0) > 0 and sp not in result.values():
            raise DomainError(
                "insufficient_data",
                f"split '{sp.value}' would be empty with {len(group_split)} source group(s); add data or change ratios",
            )
    return result


@dataclass
class VersionPlan:
    task_type: TrainingTaskType
    members: list[dict] = field(default_factory=list)


def check_member_addable(
    *,
    sample_status: TrainingSampleStatus,
    sample_task: TrainingTaskType,
    dataset_task: TrainingTaskType,
    source_type: TrainingSourceType,
    consent_granted: bool,
    excluded_reason: str | None,
) -> None:
    if sample_status != S.APPROVED:
        raise DomainError("sample_not_approved", f"sample status is '{sample_status.value}', not approved")
    if sample_task != dataset_task:
        raise DomainError("task_mismatch", "sample was approved for a different task_type")
    if excluded_reason:
        raise DomainError("benchmark_leakage", f"sample is excluded from training: {excluded_reason}")
    if source_type == TrainingSourceType.STUDENT and not consent_granted:
        raise DomainError("consent_required", "no effective consent (never given or withdrawn)")


def validate_scores_complete(scores: dict[str, float]) -> bool:
    return set(scores) == set(DIMENSIONS)
