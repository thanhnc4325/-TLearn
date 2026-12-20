"""DS-1 domain rules (pure). DB-level enforcement is exercised on a scratch Postgres in
tests/integration/test_training_data_pg.py."""

import itertools

import pytest

from app.models.enums import TrainingSampleStatus as S
from app.models.enums import TrainingSourceType as Src
from app.models.enums import TrainingSplit
from app.models.enums import TrainingTaskType as T
from app.services.training_data import domain
from app.services.training_data.domain import DomainError, SampleFacts


def F(**kw) -> SampleFacts:
    base = dict(source_type=Src.STUDENT, task_type=T.SPEAKING_SCORING, status=S.PENDING_TEACHER_REVIEW,
                consent_granted=True, has_verified_transcript=True, has_complete_independent_scores=True,
                teacher_submitted=True)
    base.update(kw)
    return SampleFacts(**base)


def code(facts, to, actor, reason=None):
    with pytest.raises(DomainError) as e:
        domain.check_sample_transition(facts, to, actor=actor, reason=reason)
    return e.value.code


def test_initial_status_per_source() -> None:
    assert domain.INITIAL_STATUS[Src.STUDENT] == S.PENDING_TEACHER_REVIEW
    assert domain.INITIAL_STATUS[Src.TEACHER] == S.PENDING_TEACHER_REVIEW
    assert domain.INITIAL_STATUS[Src.EXTERNAL] == S.PENDING_ADMIN  # no teacher stage


def test_every_unlisted_transition_is_forbidden() -> None:
    for a, b in itertools.product(S, S):
        if (a, b) not in domain.TRANSITIONS:
            assert code(F(status=a), b, "admin") == "transition_forbidden", (a, b)


def test_rejected_and_withdrawn_are_terminal() -> None:
    for end in (S.REJECTED, S.WITHDRAWN):
        for b in S:
            assert code(F(status=end), b, "admin") == "transition_forbidden"


def test_teacher_submit_requires_transcript_review_and_independent_scores() -> None:
    f = F()
    domain.check_sample_transition(f, S.PENDING_ADMIN, actor="teacher")
    assert code(F(has_verified_transcript=False), S.PENDING_ADMIN, "teacher") == "transcript_review_required"
    assert code(F(has_complete_independent_scores=False), S.PENDING_ADMIN, "teacher") == "independent_scores_required"
    # ASR does not need scores, only a verified transcript
    domain.check_sample_transition(F(task_type=T.ASR, has_complete_independent_scores=False), S.PENDING_ADMIN, actor="teacher")


def test_actor_is_enforced() -> None:
    assert code(F(), S.PENDING_ADMIN, "admin") == "wrong_actor"
    assert code(F(status=S.PENDING_ADMIN), S.APPROVED, "teacher") == "wrong_actor"
    assert code(F(status=S.APPROVED), S.WITHDRAWN, "admin") == "wrong_actor"  # system only


def test_admin_approval_needs_teacher_submission_except_external() -> None:
    pend = dict(status=S.PENDING_ADMIN)
    domain.check_sample_transition(F(**pend), S.APPROVED, actor="admin")
    assert code(F(teacher_submitted=False, **pend), S.APPROVED, "admin") == "teacher_review_required"
    ext = F(source_type=Src.EXTERNAL, task_type=T.ASR, consent_granted=False, has_verified_transcript=False,
            teacher_submitted=False, external_transcript_verified=True, **pend)
    domain.check_sample_transition(ext, S.APPROVED, actor="admin")


def test_reject_and_needs_correction_need_reason() -> None:
    for to in (S.REJECTED, S.NEEDS_CORRECTION):
        assert code(F(status=S.PENDING_ADMIN), to, "admin", reason=" ") == "reason_required"
        domain.check_sample_transition(F(status=S.PENDING_ADMIN), to, actor="admin", reason="bad audio")


def test_student_sample_never_advances_without_effective_consent() -> None:
    for to, actor, st in [(S.PENDING_ADMIN, "teacher", S.PENDING_TEACHER_REVIEW), (S.APPROVED, "admin", S.PENDING_ADMIN)]:
        assert code(F(consent_granted=False, status=st), to, actor) == "consent_required"
    # withdrawal itself is always allowed (system)
    domain.check_sample_transition(F(consent_granted=False, status=S.APPROVED), S.WITHDRAWN, actor="system")


def test_external_has_no_teacher_stage() -> None:
    assert code(F(source_type=Src.EXTERNAL, consent_granted=False, task_type=T.ASR),
                S.PENDING_ADMIN, "teacher") == "transition_forbidden"


# ---- compatibility is per task, never inferred ---------------------------------------------------------


def test_asr_needs_audio_and_verified_transcript_only() -> None:
    assert domain.compatibility_gaps(F(task_type=T.ASR, has_complete_independent_scores=False)) == []
    assert domain.compatibility_gaps(F(task_type=T.ASR, has_verified_transcript=False)) == ["verified_transcript"]
    assert "audio" in domain.compatibility_gaps(F(task_type=T.ASR, has_audio=False))


def test_scoring_needs_reference_scores_asr_validity_is_not_enough() -> None:
    f = F(has_complete_independent_scores=False)
    assert "independent_reference_scores" in domain.compatibility_gaps(f)
    ext = F(source_type=Src.EXTERNAL, has_complete_independent_scores=False, external_transcript_verified=True,
            has_verified_transcript=False)
    assert domain.compatibility_gaps(ext) == ["reference_scores"]


def test_pronunciation_and_dialogue_need_their_own_labels() -> None:
    p = F(task_type=T.PRONUNCIATION)
    assert set(domain.compatibility_gaps(p)) == {"pronunciation_labels", "reference_text"}
    ok = F(task_type=T.PRONUNCIATION, context={"reference_text": "hello"}, annotation_kinds=frozenset({"pronunciation_label"}))
    assert domain.compatibility_gaps(ok) == []
    d = F(task_type=T.DIALOGUE_EVALUATION)
    assert set(domain.compatibility_gaps(d)) == {"dialogue_context", "human_evaluation_labels"}
    dok = F(task_type=T.DIALOGUE_EVALUATION, context={"dialogue": [{"role": "a", "text": "hi"}]},
            annotation_kinds=frozenset({"dialogue_evaluation_label"}))
    assert domain.compatibility_gaps(dok) == []


def test_admin_cannot_approve_a_sample_incompatible_with_its_task() -> None:
    f = F(status=S.PENDING_ADMIN, task_type=T.PRONUNCIATION)
    assert code(f, S.APPROVED, "admin") == "incompatible_with_task"


# ---- members -------------------------------------------------------------------------------------------


def _addable(**kw):
    base = dict(sample_status=S.APPROVED, sample_task=T.ASR, dataset_task=T.ASR, source_type=Src.TEACHER,
                consent_granted=False, excluded_reason=None)
    base.update(kw)
    domain.check_member_addable(**base)


def test_member_rules() -> None:
    _addable()
    for kw, c in [
        (dict(sample_status=S.PENDING_ADMIN), "sample_not_approved"),
        (dict(sample_status=S.WITHDRAWN), "sample_not_approved"),
        (dict(sample_task=T.SPEAKING_SCORING), "task_mismatch"),
        (dict(excluded_reason="audio_sha256: benchmark"), "benchmark_leakage"),
        (dict(source_type=Src.STUDENT, consent_granted=False), "consent_required"),
    ]:
        with pytest.raises(DomainError) as e:
            _addable(**kw)
        assert e.value.code == c
    _addable(source_type=Src.STUDENT, consent_granted=True)


# ---- splits ---------------------------------------------------------------------------------------------


def _members(n_groups, per_group=3):
    return [(f"s{g}-{i}", f"group{g}") for g in range(n_groups) for i in range(per_group)]


def test_splits_are_deterministic_and_group_safe() -> None:
    m = _members(40)
    a = domain.assign_splits(m, ratios=domain.DEFAULT_RATIOS, seed=7)
    assert a == domain.assign_splits(m, ratios=domain.DEFAULT_RATIOS, seed=7)
    assert a != domain.assign_splits(m, ratios=domain.DEFAULT_RATIOS, seed=8)
    by_group = {}
    for sid, g in m:
        by_group.setdefault(g, set()).add(a[sid])
    assert all(len(v) == 1 for v in by_group.values())  # no group straddles two splits
    assert {TrainingSplit.TRAIN, TrainingSplit.VALIDATION, TrainingSplit.TEST} == set(a.values())


def test_split_proportions_are_roughly_respected() -> None:
    a = domain.assign_splits(_members(500, per_group=1), ratios={"train": 0.8, "validation": 0.1, "test": 0.1}, seed=1)
    share = sum(1 for v in a.values() if v == TrainingSplit.TRAIN) / len(a)
    assert 0.74 < share < 0.86


def test_empty_requested_split_is_an_error_not_hidden() -> None:
    with pytest.raises(DomainError) as e:
        domain.assign_splits(_members(1), ratios={"train": 0.5, "validation": 0.5}, seed=3)
    assert e.value.code == "insufficient_data"


def test_bad_ratios_rejected() -> None:
    for r in ({"train": 0.5, "test": 0.4}, {"train": 1.0, "dev": 0.0}):
        with pytest.raises(DomainError) as e:
            domain.assign_splits(_members(3), ratios=r, seed=1)
        assert e.value.code == "bad_ratios"
    assert set(domain.assign_splits(_members(3), ratios={"train": 1.0}, seed=1).values()) == {TrainingSplit.TRAIN}
