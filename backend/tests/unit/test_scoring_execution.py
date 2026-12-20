"""Execution-service rules with in-memory fakes: no DB, no Redis, no network, no model."""
import asyncio
import dataclasses

import pytest

from app.models.enums import AiModelOrigin, AiModelStatus
from app.services.ai.model_selection import Audience, OptionFacts, SelectionError
from app.services.speaking.scoring_execution import (
    ExecutionFailed,
    ExecutionRequest,
    RunHandle,
    RunKind,
    ScoringExecutionService,
)

DIG = "a" * 64
BASE = OptionFacts("speaking-8b", "Qwen3:8B", "ver-base", AiModelStatus.ACTIVE, AiModelOrigin.EXTERNAL_PULL, True, True, True, True, True, DIG, DIG, True,
                   model_key="qwen3-8b", version_label="v1", artifact_ref="qwen3:8b", config_sha256="1" * 64)
CAND = dataclasses.replace(BASE, option_id="speaking-1p7b", display_name="Qwen3-1.7B", version_id="ver-cand", status=AiModelStatus.REGISTERED, is_baseline=False,
                           is_default=False, origin=AiModelOrigin.TRAINING_OUTPUT, artifact_ref="student:1")


class Options:
    def __init__(self, facts):
        self.facts = facts

    async def load(self):
        return self.facts


class Quota:
    def __init__(self, *, fail=False, refund_ok=True):
        self.charged, self.refunded, self.fail, self.refund_ok = [], [], fail, refund_ok

    async def charge(self, uid):
        if self.fail:
            raise RuntimeError("429")
        self.charged.append(uid)
        return f"res:{uid}:{len(self.charged)}"

    async def refund(self, res):
        self.refunded.append(res)
        return self.refund_ok


class Factory:
    def __init__(self):
        self.calls = []

    def for_option(self, facts, audience):
        self.calls.append((facts.option_id, audience))
        return object()


class Store:
    def __init__(self, fail_create=False):
        self.created, self.completed, self.failed, self.fail_create = [], [], [], fail_create

    async def create(self, req, chosen, cid, quota_charged):
        if self.fail_create:
            raise RuntimeError("db down")
        self.created.append((req.kind, chosen.option_id, cid, quota_charged, req.actor_id, req.submission_id))
        return RunHandle(f"run-{len(self.created)}", cid)

    async def complete(self, run, *, req, identity, evaluation, latency_ms):
        self.completed.append((run, identity, evaluation, latency_ms))

    async def fail(self, run, *, error, quota_refunded):
        self.failed.append((run, error, quota_refunded))


def req(kind=RunKind.ORIGINAL, option=None, quota_uid="stu", actor="stu", aud=Audience.STUDENT, owner="stu"):
    return ExecutionRequest(kind, aud, actor, "sub-1", owner, "Talk about food", "I like rice", [], option, quota_uid)


class _Clock:
    """each call advances 0.25 s, so a scoring call measured by two reads lasts 250 ms (and concurrent runs never exhaust it)"""
    def __init__(self):
        self.t = -0.25

    def __call__(self):
        self.t += 0.25
        return self.t


def build(scorer, facts=None, quota=None, store=None):
    ids = iter(f"corr-{i}" for i in range(100))
    q, s, f = quota or Quota(), store or Store(), Factory()
    return ScoringExecutionService(options=Options(facts or [BASE, CAND]), factory=f, quota=q, store=s, scorer=scorer, new_id=lambda: next(ids), clock=_Clock()), q, s, f


def make_eval(content=30.0, grammar=20.0, vocabulary=15.0, fluency=12.0):
    from app.services.speaking.speaking_evaluation_service import SpeakingEvaluation, SpeakingRubricItem

    items = [SpeakingRubricItem(category=c, score=v, max_score=m, feedback=f"{c} feedback") for c, v, m in
             (("content", content, 40), ("grammar", grammar, 25), ("vocabulary", vocabulary, 20), ("fluency", fluency, 15))]
    return SpeakingEvaluation(overall_score=content + grammar + vocabulary + fluency, max_score=100, rubric_breakdown=items, overall_feedback="ok",
                              grammar_notes=[], vocabulary_notes=[], fluency_notes=[], corrected_version="x", strengths=[], suggestions=[])


async def ok_scorer(**kw):
    assert kw["charge_quota"] is False, "the scorer must never charge quota itself"
    return make_eval()


def run(coro):
    return asyncio.run(coro)


def test_baseline_success_records_actual_identity_correlation_and_quota():
    svc, q, s, f = build(ok_scorer)
    r = run(svc.execute(req()))
    assert r.identity.artifact_ref == "qwen3:8b" and r.identity.artifact_digest == DIG and r.identity.version_id == "ver-base" and r.identity.option_id == "speaking-8b"
    assert r.run.correlation_id == "corr-0" and r.quota_charged and r.latency_ms == 250
    assert q.charged == ["stu"] and q.refunded == [] and len(s.created) == 1 and len(s.completed) == 1 and s.failed == []


def test_ineligible_option_fails_before_quota_or_run_row():
    svc, q, s, f = build(ok_scorer)
    with pytest.raises(SelectionError) as e:
        run(svc.execute(req(option="speaking-1p7b")))
    assert e.value.code == "not_active" and q.charged == [] and s.created == [] and f.calls == []


def test_unknown_option_is_rejected_without_side_effects():
    svc, q, s, _ = build(ok_scorer)
    with pytest.raises(SelectionError):
        run(svc.execute(req(option="../etc/passwd")))
    assert q.charged == [] and s.created == []


def test_quota_exceeded_creates_no_run_row():
    svc, q, s, _ = build(ok_scorer, quota=Quota(fail=True))
    with pytest.raises(RuntimeError):
        run(svc.execute(req()))
    assert s.created == []


def test_scorer_failure_refunds_once_and_marks_the_run_failed_with_the_flag():
    async def boom(**kw):
        raise ValueError("model returned invalid JSON")
    svc, q, s, _ = build(boom)
    with pytest.raises(ExecutionFailed) as e:
        run(svc.execute(req()))
    assert q.refunded == ["res:stu:1"] and e.value.quota_refunded is True and e.value.run_id == "run-1"
    assert s.completed == [] and s.failed[0][2] is True and "invalid JSON" in s.failed[0][1]


def test_failed_refund_is_recorded_as_not_refunded():
    async def boom(**kw):
        raise ValueError("x")
    svc, q, s, _ = build(boom, quota=Quota(refund_ok=False))
    with pytest.raises(ExecutionFailed) as e:
        run(svc.execute(req()))
    assert e.value.quota_refunded is False and s.failed[0][2] is False and len(q.refunded) == 1


def test_run_row_creation_failure_refunds_the_reservation():
    svc, q, s, _ = build(ok_scorer, store=Store(fail_create=True))
    with pytest.raises(RuntimeError):
        run(svc.execute(req()))
    assert q.refunded == ["res:stu:1"]


def test_no_quota_user_means_no_charge_and_no_refund():
    async def boom(**kw):
        raise ValueError("x")
    svc, q, s, _ = build(boom)
    with pytest.raises(ExecutionFailed) as e:
        run(svc.execute(req(kind=RunKind.TEACHER_RESCORE, quota_uid=None, actor="t1", aud=Audience.TEACHER)))
    assert q.charged == [] and q.refunded == [] and e.value.quota_refunded is False


def test_teacher_self_charges_the_teachers_own_quota_with_the_same_mechanism():
    svc, q, s, _ = build(ok_scorer)
    run(svc.execute(req(kind=RunKind.TEACHER_SELF, quota_uid="t1", actor="t1", owner="t1", aud=Audience.TEACHER)))
    assert q.charged == ["t1"] and s.created[0][0] == RunKind.TEACHER_SELF


def test_rescore_creates_a_new_run_for_the_original_submission_and_never_touches_the_student_quota():
    svc, q, s, _ = build(ok_scorer)
    r = run(svc.execute(req(kind=RunKind.TEACHER_RESCORE, quota_uid="t1", actor="t1", owner="stu", aud=Audience.TEACHER)))
    kind, opt, cid, qc, actor, sub = s.created[0]
    assert (kind, actor, sub) == (RunKind.TEACHER_RESCORE, "t1", "sub-1") and q.charged == ["t1"] and "stu" not in q.charged
    r2 = run(svc.execute(req(kind=RunKind.TEACHER_RESCORE, quota_uid="t1", actor="t1", owner="stu", aud=Audience.TEACHER)))
    assert r2.run.correlation_id != r.run.correlation_id


def test_the_service_has_no_handle_on_submissions_grades_or_progress():
    import inspect

    import app.services.speaking.scoring_execution as m
    src = inspect.getsource(m)
    for forbidden in ("SpeakingSubmission", "teacher_override_score", "Progress", "Enrollment", "AsyncSession", "import app.models", "from app.models"):
        assert forbidden not in src.replace("from app.models.enums", ""), forbidden


def test_concurrent_executions_each_reserve_their_own_quota_unit_and_correlation():
    svc, q, s, _ = build(ok_scorer)

    async def go():
        return await asyncio.gather(*[svc.execute(req()) for _ in range(5)])

    rs = run(go())
    assert len(q.charged) == 5 and len({r.run.correlation_id for r in rs}) == 5


def _boom():
    async def boom(**kw):
        raise ValueError("model returned invalid JSON")
    return boom


def test_legacy_student_semantics_charge_at_scoring_and_never_refund_a_scoring_failure():
    svc, q, s, _ = build(_boom())
    r = dataclasses.replace(req(), refund_on_failure=False)
    with pytest.raises(ExecutionFailed) as e:
        run(svc.execute(r))
    assert q.charged == ["stu"] and q.refunded == [] and e.value.quota_refunded is False and s.failed[0][2] is False


def test_legacy_student_semantics_still_return_the_unit_when_the_run_row_could_not_be_created():
    svc, q, s, _ = build(ok_scorer, store=Store(fail_create=True))
    with pytest.raises(RuntimeError):
        run(svc.execute(dataclasses.replace(req(), refund_on_failure=False)))
    assert q.refunded == ["res:stu:1"]


def test_quota_policy_student_original_is_legacy_teacher_runs_share_the_teachers_own_counter():
    from app.services.speaking.quota_policy import decide_quota
    orig = decide_quota(RunKind.ORIGINAL, actor_id="stu", submission_owner_id="stu")
    assert (orig.quota_user_id, orig.refund_on_failure) == ("stu", False)
    selfq = decide_quota(RunKind.TEACHER_SELF, actor_id="t1", submission_owner_id="t1")
    assert (selfq.quota_user_id, selfq.refund_on_failure) == ("t1", True)
    resc = decide_quota(RunKind.TEACHER_RESCORE, actor_id="t1", submission_owner_id="stu")
    assert (resc.quota_user_id, resc.refund_on_failure) == ("t1", True), "a re-score is charged to the initiating teacher, never to the student"
    with pytest.raises(ValueError):
        decide_quota("bogus", actor_id="a", submission_owner_id="b")


def test_teacher_self_and_rescore_draw_from_one_shared_counter_and_each_refunds_once():
    svc, q, s, _ = build(_boom())
    for kind, owner in ((RunKind.TEACHER_SELF, "t1"), (RunKind.TEACHER_RESCORE, "stu")):
        with pytest.raises(ExecutionFailed):
            run(svc.execute(req(kind=kind, quota_uid="t1", actor="t1", aud=Audience.TEACHER, owner=owner)))
    assert q.charged == ["t1", "t1"] and len(q.refunded) == 2 and len(set(q.refunded)) == 2


def test_run_conflict_on_creation_refunds_the_reservation_and_propagates_as_such():
    from app.services.speaking.scoring_execution import RunConflict

    class ConflictStore(Store):
        async def create(self, *a, **k):
            raise RunConflict("rescore_in_progress")
    svc, q, s, _ = build(ok_scorer, store=ConflictStore())
    with pytest.raises(RunConflict):
        run(svc.execute(req(kind=RunKind.TEACHER_RESCORE, quota_uid="t1", actor="t1", aud=Audience.TEACHER, owner="stu")))
    assert q.charged == ["t1"] and q.refunded == ["res:t1:1"], "charged once, returned once; nothing was scored"
