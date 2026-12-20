"""Model lifecycle rules (pure, no I/O) -- docs/TLEARN_SMS_PRE_MODEL_REGISTRY_SPEC.md §5.

The same invariants are enforced a second time by PostgreSQL triggers (decision D-6).
This module is the application-level check and the single source of truth for which
transitions exist, who may perform them and what must hold first.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.models.enums import AiEvaluationStatus, AiModelOrigin, AiModelStatus

S = AiModelStatus

# statuses from which the identity/config columns are frozen (spec §7)
FROZEN_FROM: frozenset[AiModelStatus] = frozenset(
    {S.EVALUATING, S.EVALUATION_PASSED, S.APPROVED, S.ACTIVE, S.DISABLED, S.REJECTED, S.ARCHIVED}
)


class TransitionError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Rule:
    admin_only: bool  # False => the evaluation system may also perform it
    reason_required: bool
    needs_digest: bool = False  # D-5: digest re-verified right before this transition


# (from, to) -> rule. Anything not listed is forbidden.
TRANSITIONS: dict[tuple[AiModelStatus, AiModelStatus], Rule] = {
    (S.REGISTERED, S.EVALUATING): Rule(False, False, needs_digest=True),
    (S.EVALUATING, S.REGISTERED): Rule(False, True),
    (S.EVALUATING, S.EVALUATION_PASSED): Rule(False, False),
    (S.REGISTERED, S.REJECTED): Rule(True, True),
    (S.EVALUATING, S.REJECTED): Rule(True, True),
    (S.EVALUATION_PASSED, S.REJECTED): Rule(True, True),
    (S.EVALUATION_PASSED, S.APPROVED): Rule(True, True),
    (S.APPROVED, S.ACTIVE): Rule(True, False, needs_digest=True),
    (S.ACTIVE, S.APPROVED): Rule(True, True),
    (S.APPROVED, S.DISABLED): Rule(True, True),
    (S.ACTIVE, S.DISABLED): Rule(True, True),
    (S.DISABLED, S.APPROVED): Rule(True, True, needs_digest=True),
    (S.REGISTERED, S.ARCHIVED): Rule(True, True),
    (S.REJECTED, S.ARCHIVED): Rule(True, True),
    (S.DISABLED, S.ARCHIVED): Rule(True, True),
}


@dataclass
class Facts:
    """Everything a guard may need, gathered by the caller (DB layer / evaluation layer)."""

    status: AiModelStatus
    origin: AiModelOrigin
    bootstrap: bool = False
    passed_run_id: Any = None
    active_binding_count: int = 0
    # evaluation layer (SMS-PRE-2) supplies these for EVALUATING -> EVALUATION_PASSED
    evaluation_run_id: Any = None
    run_verdict_pass: bool = False
    run_reviewer_confirmed: bool = False
    # None = not checked. D-5: required True for transitions flagged needs_digest.
    digest_verified: bool | None = None
    fingerprint_unchanged: bool = True
    # tasks the version declared compatible with
    declared_tasks: frozenset[str] = frozenset()


def check_transition(
    facts: Facts, to_status: AiModelStatus, *, actor_is_admin: bool, reason: str | None
) -> Rule:
    key = (facts.status, to_status)
    rule = TRANSITIONS.get(key)
    if rule is None:
        raise TransitionError(
            "transition_forbidden",
            f"Không thể chuyển model từ '{facts.status.value}' sang '{to_status.value}'.",
        )
    if rule.admin_only and not actor_is_admin:
        raise TransitionError("admin_required", "Chỉ Admin được thực hiện chuyển trạng thái này.")
    if rule.reason_required and not (reason and reason.strip()):
        raise TransitionError("reason_required", "Cần ghi lý do cho chuyển trạng thái này.")
    if rule.needs_digest and facts.digest_verified is not True:
        raise TransitionError(
            "digest_not_verified",
            "Chưa xác minh digest của model ngay trước thao tác này (hoặc digest không khớp).",
        )

    if to_status == S.EVALUATING and facts.evaluation_run_id is None:
        raise TransitionError("evaluation_run_required", "Cần một evaluation run đang chạy.")

    if to_status == S.EVALUATION_PASSED:
        if not (facts.run_verdict_pass and facts.run_reviewer_confirmed):
            raise TransitionError(
                "evaluation_not_passed",
                "Chỉ chuyển sang evaluation_passed khi verdict=PASS và reviewer đã xác nhận.",
            )
        if facts.evaluation_run_id is None:
            raise TransitionError("evaluation_run_required", "Thiếu evaluation run căn cứ.")

    if to_status == S.APPROVED:
        if facts.status == S.EVALUATION_PASSED:
            # the ONLY path to APPROVED: an evaluation that passed for this exact fingerprint
            if facts.passed_run_id is None:
                raise TransitionError(
                    "evaluation_required", "Model chưa có evaluation đạt nên không thể APPROVED."
                )
            if not facts.fingerprint_unchanged:
                raise TransitionError(
                    "fingerprint_changed", "Cấu hình/artifact đã đổi sau evaluation; cần version mới."
                )
        elif facts.status == S.DISABLED and not facts.fingerprint_unchanged:
            raise TransitionError("fingerprint_changed", "Không thể bật lại: fingerprint đã đổi.")

    if to_status == S.ACTIVE:
        if facts.origin == AiModelOrigin.TRAINING_CHECKPOINT:
            raise TransitionError(
                "checkpoint_not_servable", "Checkpoint đang training không thể ACTIVE."
            )
        if facts.active_binding_count < 1 and not facts.bootstrap:
            raise TransitionError(
                "binding_required", "Cần ít nhất một binding đang hoạt động cho task tương thích."
            )

    if to_status == S.APPROVED and facts.status == S.ACTIVE and facts.active_binding_count > 0:
        raise TransitionError("binding_active", "Hãy gỡ binding trước khi hạ về APPROVED.")

    if to_status == S.ARCHIVED and facts.active_binding_count > 0:
        raise TransitionError("binding_active", "Không thể lưu trữ khi còn binding đang hoạt động.")

    return rule


def apply_transition(
    version: Any,
    facts: Facts,
    to_status: AiModelStatus,
    *,
    actor_user_id: Any,
    actor_is_admin: bool,
    reason: str | None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validates, mutates `version` and returns the audit-event payload. The caller must
    persist the version and the event in ONE transaction."""
    check_transition(facts, to_status, actor_is_admin=actor_is_admin, reason=reason)
    now = now or datetime.now(UTC)
    from_status = version.status
    version.status = to_status
    if to_status == S.APPROVED and from_status == S.EVALUATION_PASSED:
        version.approved_by = actor_user_id
        version.approved_at = now
    if to_status == S.ACTIVE:
        version.activated_at = now
    if to_status == S.DISABLED:
        version.disabled_at = now
        version.disabled_reason = reason
    if to_status == S.EVALUATING:
        version.evaluation_status = AiEvaluationStatus.IN_PROGRESS
    if to_status == S.EVALUATION_PASSED:
        version.evaluation_status = AiEvaluationStatus.PASSED
        version.passed_run_id = facts.evaluation_run_id
    if to_status == S.REGISTERED and from_status == S.EVALUATING:
        version.evaluation_status = AiEvaluationStatus.NOT_EVALUATED
    return {
        "from_status": from_status,
        "to_status": to_status,
        "actor_user_id": actor_user_id,
        "reason": reason,
        "evaluation_run_id": facts.evaluation_run_id,
    }


def selectable_for(
    audience: str,
    status: AiModelStatus,
    origin: AiModelOrigin,
    *,
    binding_active: bool,
    selectable_by_students: bool = False,
    selectable_by_teachers: bool = False,
) -> bool:
    """A version is offered to an audience ("student" | "teacher") only if it is ACTIVE, not a
    training checkpoint, and has an ACTIVE binding that the Admin flagged selectable for THAT
    audience. Nothing else qualifies (never training / candidate / failed / disabled models)."""
    if audience not in ("student", "teacher"):
        return False
    flag = selectable_by_students if audience == "student" else selectable_by_teachers
    return (
        status == S.ACTIVE
        and origin != AiModelOrigin.TRAINING_CHECKPOINT
        and binding_active
        and flag
    )


def student_visible(status: AiModelStatus, origin: AiModelOrigin, *, binding_active: bool,
                    selectable: bool) -> bool:
    """Kept for the earlier student-only call sites/tests."""
    return selectable_for(
        "student", status, origin, binding_active=binding_active, selectable_by_students=selectable
    )


def canonical_sha256(obj: Any) -> str:
    data = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def compute_fingerprint(
    *,
    provider: str,
    artifact_ref: str,
    artifact_digest: str | None,
    artifact_sha256: str | None,
    config_sha256: str,
    model_key: str,
    dataset_version_ref: Any = None,
    training_run_ref: Any = None,
) -> str:
    return canonical_sha256(
        {
            "provider": provider,
            "artifact_ref": artifact_ref,
            "artifact_digest": artifact_digest,
            "artifact_sha256": artifact_sha256,
            "config_sha256": config_sha256,
            "model_key": model_key,
            "dataset_version_ref": str(dataset_version_ref) if dataset_version_ref else None,
            "training_run_ref": str(training_run_ref) if training_run_ref else None,
        }
    )
