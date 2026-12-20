"""SMS-PRE-1 -- Model Registry lifecycle rules (pure logic; DB-level triggers are rehearsed
separately on a scratch Postgres, see docs/TLEARN_SMS_REGISTRY_IMPLEMENTATION_REPORT.md)."""

import itertools
import uuid
from types import SimpleNamespace

import pytest

from app.models.enums import AiEvaluationStatus, AiModelOrigin, AiModelStatus
from app.services.ai.model_registry import lifecycle
from app.services.ai.model_registry.lifecycle import Facts, TransitionError

S = AiModelStatus
RUN = uuid.uuid4()


def _facts(status, **kw):
    base = dict(status=status, origin=AiModelOrigin.EXTERNAL_PULL, digest_verified=True)
    base.update(kw)
    return Facts(**base)


def _version(status=S.REGISTERED):
    return SimpleNamespace(
        status=status,
        approved_by=None,
        approved_at=None,
        activated_at=None,
        disabled_at=None,
        disabled_reason=None,
        evaluation_status=AiEvaluationStatus.NOT_EVALUATED,
        passed_run_id=None,
    )


def _go(status, to, *, admin=True, reason="because", **kw):
    v = _version(status)
    f = _facts(status, **kw)
    return v, lifecycle.apply_transition(
        v, f, to, actor_user_id=uuid.uuid4(), actor_is_admin=admin, reason=reason
    )


def _code(status, to, **kw):
    with pytest.raises(TransitionError) as exc:
        _go(status, to, **kw)
    return exc.value.code


# --- the transition table is closed ------------------------------------------------


def test_every_pair_not_in_table_is_forbidden() -> None:
    for a, b in itertools.product(S, S):
        if (a, b) in lifecycle.TRANSITIONS:
            continue
        assert _code(a, b) == "transition_forbidden", (a, b)


def test_archived_is_terminal() -> None:
    for b in S:
        assert _code(S.ARCHIVED, b) == "transition_forbidden"


# --- the happy path ---------------------------------------------------------------


def test_full_happy_path_with_audit_payloads() -> None:
    v = _version(S.REGISTERED)
    admin = uuid.uuid4()

    def step(to, **kw):
        f = _facts(v.status, passed_run_id=v.passed_run_id, **kw)
        return lifecycle.apply_transition(
            v, f, to, actor_user_id=admin, actor_is_admin=True, reason="why"
        )

    step(S.EVALUATING, evaluation_run_id=RUN)
    assert v.evaluation_status == AiEvaluationStatus.IN_PROGRESS
    step(S.EVALUATION_PASSED, evaluation_run_id=RUN, run_verdict_pass=True, run_reviewer_confirmed=True)
    assert v.evaluation_status == AiEvaluationStatus.PASSED and v.passed_run_id == RUN
    ev = step(S.APPROVED)
    assert v.approved_by == admin and v.approved_at is not None
    assert ev["from_status"] == S.EVALUATION_PASSED and ev["to_status"] == S.APPROVED
    step(S.ACTIVE, active_binding_count=1)
    assert v.activated_at is not None
    step(S.DISABLED)
    assert v.disabled_reason == "why"


# --- explicit prohibitions from the spec -------------------------------------------


def test_cannot_approve_without_evaluation_passed() -> None:
    for start in (S.REGISTERED, S.EVALUATING):
        assert _code(start, S.APPROVED) == "transition_forbidden"
    assert _code(S.EVALUATION_PASSED, S.APPROVED, passed_run_id=None) == "evaluation_required"


def test_evaluation_passed_needs_pass_verdict_and_reviewer_confirmation() -> None:
    base = dict(evaluation_run_id=RUN)
    assert _code(S.EVALUATING, S.EVALUATION_PASSED, **base) == "evaluation_not_passed"
    assert (
        _code(S.EVALUATING, S.EVALUATION_PASSED, run_verdict_pass=True, **base)
        == "evaluation_not_passed"
    )
    assert (
        _code(S.EVALUATING, S.EVALUATION_PASSED, run_reviewer_confirmed=True, **base)
        == "evaluation_not_passed"
    )


def test_approval_rejected_when_fingerprint_changed_after_evaluation() -> None:
    assert (
        _code(S.EVALUATION_PASSED, S.APPROVED, passed_run_id=RUN, fingerprint_unchanged=False)
        == "fingerprint_changed"
    )


def test_training_checkpoint_can_never_be_active() -> None:
    assert (
        _code(S.APPROVED, S.ACTIVE, origin=AiModelOrigin.TRAINING_CHECKPOINT, active_binding_count=1)
        == "checkpoint_not_servable"
    )


def test_active_requires_a_binding_unless_bootstrap_baseline() -> None:
    assert _code(S.APPROVED, S.ACTIVE, active_binding_count=0) == "binding_required"
    _go(S.APPROVED, S.ACTIVE, active_binding_count=0, bootstrap=True)  # allowed


def test_admin_only_transitions_reject_non_admin() -> None:
    assert _code(S.EVALUATION_PASSED, S.APPROVED, admin=False, passed_run_id=RUN) == "admin_required"
    assert _code(S.ACTIVE, S.DISABLED, admin=False) == "admin_required"
    assert _code(S.REGISTERED, S.REJECTED, admin=False) == "admin_required"


def test_system_may_start_and_finish_evaluation_but_not_approve() -> None:
    _go(S.REGISTERED, S.EVALUATING, admin=False, evaluation_run_id=RUN)
    _go(
        S.EVALUATING, S.EVALUATION_PASSED, admin=False, evaluation_run_id=RUN,
        run_verdict_pass=True, run_reviewer_confirmed=True,
    )


def test_reasons_are_mandatory_where_required() -> None:
    for a, b in [(S.ACTIVE, S.DISABLED), (S.APPROVED, S.DISABLED), (S.REGISTERED, S.REJECTED),
                 (S.EVALUATION_PASSED, S.APPROVED), (S.DISABLED, S.APPROVED)]:
        for r in (None, "", "   "):
            assert (
                _code(a, b, reason=r, passed_run_id=RUN, fingerprint_unchanged=True) == "reason_required"
            ), (a, b)


def test_digest_must_be_verified_before_evaluating_activating_reenabling() -> None:
    assert _code(S.REGISTERED, S.EVALUATING, evaluation_run_id=RUN, digest_verified=None) == "digest_not_verified"
    assert _code(S.REGISTERED, S.EVALUATING, evaluation_run_id=RUN, digest_verified=False) == "digest_not_verified"
    assert _code(S.APPROVED, S.ACTIVE, active_binding_count=1, digest_verified=False) == "digest_not_verified"
    assert _code(S.DISABLED, S.APPROVED, digest_verified=None) == "digest_not_verified"


def test_evaluating_needs_a_run() -> None:
    assert _code(S.REGISTERED, S.EVALUATING, evaluation_run_id=None) == "evaluation_run_required"


def test_cannot_deactivate_or_archive_while_bindings_active() -> None:
    assert _code(S.ACTIVE, S.APPROVED, active_binding_count=1) == "binding_active"
    assert _code(S.DISABLED, S.ARCHIVED, active_binding_count=1) == "binding_active"


def test_disabled_reenable_only_if_fingerprint_unchanged() -> None:
    assert _code(S.DISABLED, S.APPROVED, fingerprint_unchanged=False) == "fingerprint_changed"
    _go(S.DISABLED, S.APPROVED, fingerprint_unchanged=True)


def test_failed_evaluation_run_returns_to_registered_and_resets_status() -> None:
    v, _ = _go(S.EVALUATING, S.REGISTERED, admin=False)
    assert v.evaluation_status == AiEvaluationStatus.NOT_EVALUATED


# --- student visibility ---------------------------------------------------------------


@pytest.mark.parametrize("status", [s for s in S if s != S.ACTIVE])
def test_only_active_versions_are_student_visible(status) -> None:
    assert not lifecycle.student_visible(
        status, AiModelOrigin.EXTERNAL_PULL, binding_active=True, selectable=True
    )


def test_student_visibility_needs_active_selectable_binding_and_not_checkpoint() -> None:
    ok = dict(binding_active=True, selectable=True)
    assert lifecycle.student_visible(S.ACTIVE, AiModelOrigin.TRAINING_OUTPUT, **ok)
    assert not lifecycle.student_visible(S.ACTIVE, AiModelOrigin.TRAINING_CHECKPOINT, **ok)
    assert not lifecycle.student_visible(S.ACTIVE, AiModelOrigin.EXTERNAL_PULL, binding_active=False, selectable=True)
    assert not lifecycle.student_visible(S.ACTIVE, AiModelOrigin.EXTERNAL_PULL, binding_active=True, selectable=False)


# --- fingerprint ---------------------------------------------------------------------


def test_fingerprint_is_deterministic_and_sensitive_to_every_identity_field() -> None:
    kw = dict(provider="ollama", artifact_ref="qwen3:8b", artifact_digest="d", artifact_sha256=None,
              config_sha256="c", model_key="qwen3-8b")
    base = lifecycle.compute_fingerprint(**kw)
    assert base == lifecycle.compute_fingerprint(**kw)
    for field, new in [("artifact_ref", "qwen3:4b"), ("artifact_digest", "d2"), ("artifact_sha256", "x"),
                       ("config_sha256", "c2"), ("model_key", "other")]:
        assert lifecycle.compute_fingerprint(**{**kw, field: new}) != base, field
    assert lifecycle.compute_fingerprint(**kw, dataset_version_ref=uuid.uuid4()) != base
    assert lifecycle.compute_fingerprint(**kw, training_run_ref=uuid.uuid4()) != base


def test_canonical_sha256_ignores_key_order() -> None:
    assert lifecycle.canonical_sha256({"a": 1, "b": 2}) == lifecycle.canonical_sha256({"b": 2, "a": 1})


# --- audience-aware selectability (students AND teachers; Gate D/H) ---------------------------


@pytest.mark.parametrize("audience", ["student", "teacher"])
@pytest.mark.parametrize("status", [s for s in S if s != S.ACTIVE])
def test_non_active_never_selectable_for_any_audience(audience, status) -> None:
    assert not lifecycle.selectable_for(
        audience, status, AiModelOrigin.EXTERNAL_PULL, binding_active=True,
        selectable_by_students=True, selectable_by_teachers=True,
    )


def test_selectable_flag_is_per_audience() -> None:
    kw = dict(binding_active=True)
    only_students = dict(selectable_by_students=True, selectable_by_teachers=False)
    only_teachers = dict(selectable_by_students=False, selectable_by_teachers=True)
    assert lifecycle.selectable_for("student", S.ACTIVE, AiModelOrigin.EXTERNAL_PULL, **kw, **only_students)
    assert not lifecycle.selectable_for("teacher", S.ACTIVE, AiModelOrigin.EXTERNAL_PULL, **kw, **only_students)
    assert lifecycle.selectable_for("teacher", S.ACTIVE, AiModelOrigin.EXTERNAL_PULL, **kw, **only_teachers)
    assert not lifecycle.selectable_for("student", S.ACTIVE, AiModelOrigin.EXTERNAL_PULL, **kw, **only_teachers)


def test_checkpoint_inactive_binding_and_unknown_audience_never_selectable() -> None:
    both = dict(selectable_by_students=True, selectable_by_teachers=True)
    for aud in ("student", "teacher"):
        assert not lifecycle.selectable_for(aud, S.ACTIVE, AiModelOrigin.TRAINING_CHECKPOINT, binding_active=True, **both)
        assert not lifecycle.selectable_for(aud, S.ACTIVE, AiModelOrigin.EXTERNAL_PULL, binding_active=False, **both)
    assert not lifecycle.selectable_for("admin", S.ACTIVE, AiModelOrigin.EXTERNAL_PULL, binding_active=True, **both)
    assert not lifecycle.selectable_for("", S.ACTIVE, AiModelOrigin.EXTERNAL_PULL, binding_active=True, **both)
