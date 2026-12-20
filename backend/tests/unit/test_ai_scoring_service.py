"""Teacher re-score application layer with in-memory fakes: no DB, no Redis, no network, no model."""
import asyncio
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.core.ai_scoring_flags import AiScoringFlags
from app.models.enums import AccountStatus, SpeakingSubmissionStatus, UserRole
from app.services.ai.model_selection import SelectionError
from app.services.speaking import ai_scoring_service as svc
from app.services.speaking.scoring_execution import ActualIdentity, ExecutionFailed, ExecutionResult, RunHandle, RunKind

ALL_ON = AiScoringFlags(True, True, True, True, True)
NO_SHARING = AiScoringFlags(True, True, True, True, False)
KEY = "key-12345678"


class Eval:
    def model_dump(self, mode="json"):
        return {"overall_score": 70}


def user(role=UserRole.TEACHER, active=True, status=AccountStatus.ACTIVE):
    return SimpleNamespace(id=uuid.uuid4(), role=role, is_active=active, account_status=status)


def submission(owner, lesson=None, status=SpeakingSubmissionStatus.COMPLETED, transcript="I like rice very much"):
    return SimpleNamespace(id=uuid.uuid4(), user_id=owner.id, lesson_id=lesson, topic="Food", status=status, transcript_text=transcript,
                           transcript_words=[{"word": "rice", "confidence": 0.2}, {"word": "like", "confidence": 0.9}], evaluation={"original": True})


class Db:
    def __init__(self, sub):
        self.sub, self.commits, self.executed = sub, 0, 0

    async def get(self, model, pk):
        return self.sub if self.sub is not None and self.sub.id == pk else None

    async def commit(self):
        self.commits += 1

    async def execute(self, *a, **k):
        self.executed += 1


class Rel:
    def __init__(self, owned=(), enrolled=(), shares=None):
        self.owned, self.enrolled, self.shares = set(owned), set(enrolled), shares or {}

    async def teacher_owns_course_of_lesson(self, t, lesson):
        return (t, str(lesson)) in self.owned

    async def student_enrolled_in_course_of_lesson(self, s, lesson):
        return (s, str(lesson)) in self.enrolled

    async def student_enrolled_in_teachers_course(self, s, t):
        return True

    async def share_state(self, t, sub, s):
        return self.shares.get((t, sub, s), "none")


class Idem:
    def __init__(self):
        self.keys = set()

    async def claim(self, k):
        if k in self.keys:
            return False
        self.keys.add(k)
        return True

    async def release(self, k):
        self.keys.discard(k)


class Exec:
    def __init__(self, fail=None):
        self.requests, self.fail = [], fail

    async def execute(self, req):
        self.requests.append(req)
        if self.fail:
            raise self.fail
        ident = ActualIdentity("qwen3-8b", "ver", "v1", "qwen3:8b", "d" * 64, "c" * 64, "speaking-8b")
        return ExecutionResult(RunHandle("run-1", "corr-1"), req.kind, Eval(), ident, True, 12)


def call(db, actor, sub, *, flags=ALL_ON, rel=None, ex=None, idem=None, key=KEY, option="speaking-8b"):
    return asyncio.run(svc.rescore_submission(db, actor=actor, submission_id=sub.id if sub else uuid.uuid4(), option_id=option, idempotency_key=key, flags=flags,
                                              execution=ex or Exec(), idem=idem or Idem(), relationships=rel or Rel()))


def code(exc: HTTPException):
    return exc.status_code, exc.detail["code"]


def test_flags_off_means_not_found_and_nothing_runs():
    t, stu = user(), user(UserRole.STUDENT)
    s = submission(stu, lesson=uuid.uuid4())
    ex = Exec()
    for flags in (AiScoringFlags(False, True, True, True, True), AiScoringFlags(True, False, True, True, True), AiScoringFlags(True, True, True, False, True)):
        with pytest.raises(HTTPException) as e:
            call(Db(s), t, s, flags=flags, ex=ex)
        assert code(e.value) == (404, "feature_disabled")
    assert ex.requests == []


def test_course_owner_rescore_runs_as_teacher_rescore_charged_to_the_teacher_and_leaves_the_submission_untouched():
    t, stu = user(), user(UserRole.STUDENT)
    lesson = uuid.uuid4()
    s = submission(stu, lesson=lesson)
    before = dict(vars(s))
    db, ex = Db(s), Exec()
    out = call(db, t, s, rel=Rel(owned={(str(t.id), str(lesson))}, enrolled={(str(stu.id), str(lesson))}), ex=ex)
    r = ex.requests[0]
    assert (r.kind, r.actor_id, r.quota_user_id, r.refund_on_failure) == (RunKind.TEACHER_RESCORE, str(t.id), str(t.id), True)
    assert r.submission_owner_id == str(stu.id) and r.low_confidence_words == ["rice"] and r.option_id == "speaking-8b"
    assert out.authorized_by == "course_owner" and out.evaluation == {"overall_score": 70} and out.correlation_id == "corr-1"
    assert vars(s) == before and db.commits == 0 and db.executed == 0, "re-score must not write the submission, its evaluation, grade or progress"


def test_unauthorised_teacher_gets_the_same_404_as_a_missing_submission():
    t, stu, other = user(), user(UserRole.STUDENT), user()
    lesson = uuid.uuid4()
    s = submission(stu, lesson=lesson)
    rel = Rel(owned={(str(other.id), str(lesson))}, enrolled={(str(stu.id), str(lesson))})
    with pytest.raises(HTTPException) as denied:
        call(Db(s), t, s, rel=rel)
    with pytest.raises(HTTPException) as missing:
        call(Db(None), t, None)
    assert code(denied.value) == code(missing.value) == (404, "not_found")
    assert denied.value.detail == missing.value.detail


def test_own_submission_inactive_and_unactivated_teachers_are_forbidden_with_403():
    t = user()
    own = submission(t, lesson=uuid.uuid4())
    with pytest.raises(HTTPException) as e:
        call(Db(own), t, own)
    assert code(e.value) == (403, "own_submission")
    stu = user(UserRole.STUDENT)
    s = submission(stu, lesson=uuid.uuid4())
    for bad, c in ((user(active=False), "inactive"), (user(status=AccountStatus.PENDING_ACTIVATION), "not_activated"), (user(UserRole.STUDENT), "role")):
        with pytest.raises(HTTPException) as e:
            call(Db(s), bad, s)
        assert code(e.value) == (403, c)


def test_free_topic_needs_flag_and_an_active_student_share():
    t, stu = user(), user(UserRole.STUDENT)
    s = submission(stu)
    share = {(str(t.id), str(s.id), str(stu.id)): "active"}
    with pytest.raises(HTTPException) as e:
        call(Db(s), t, s, flags=NO_SHARING, rel=Rel(shares=share))
    assert code(e.value) == (404, "not_found")
    with pytest.raises(HTTPException) as e:
        call(Db(s), t, s, rel=Rel(enrolled={(str(stu.id), "x")}))
    assert code(e.value) == (404, "not_found"), "enrolment alone is not consent"
    for state in ("expired", "revoked", "none"):
        with pytest.raises(HTTPException) as e:
            call(Db(s), t, s, rel=Rel(shares={(str(t.id), str(s.id), str(stu.id)): state}))
        assert code(e.value) == (404, "not_found")
    assert call(Db(s), t, s, rel=Rel(shares=share)).authorized_by == "student_share"


def test_original_must_be_completed_with_a_transcript():
    t, stu = user(), user(UserRole.STUDENT)
    lesson = uuid.uuid4()
    rel = Rel(owned={(str(t.id), str(lesson))}, enrolled={(str(stu.id), str(lesson))})
    for s in (submission(stu, lesson, status=SpeakingSubmissionStatus.PROCESSING), submission(stu, lesson, transcript="  ")):
        with pytest.raises(HTTPException) as e:
            call(Db(s), t, s, rel=rel)
        assert code(e.value) == (409, "original_not_ready")


def test_idempotency_key_is_validated_and_a_replay_never_executes_twice():
    t, stu = user(), user(UserRole.STUDENT)
    lesson = uuid.uuid4()
    s = submission(stu, lesson)
    rel = Rel(owned={(str(t.id), str(lesson))}, enrolled={(str(stu.id), str(lesson))})
    for bad in ("", "short", "has space 1234", "x" * 65):
        with pytest.raises(HTTPException) as e:
            call(Db(s), t, s, rel=rel, key=bad)
        assert code(e.value) == (422, "bad_idempotency_key")
    ex, idem = Exec(), Idem()
    call(Db(s), t, s, rel=rel, ex=ex, idem=idem)
    with pytest.raises(HTTPException) as e:
        call(Db(s), t, s, rel=rel, ex=ex, idem=idem)
    assert code(e.value) == (409, "duplicate_request") and len(ex.requests) == 1
    call(Db(s), t, s, rel=rel, ex=ex, idem=idem, key="another-key-1")
    assert len(ex.requests) == 2


def test_failures_release_the_key_so_the_teacher_can_retry_and_never_leak_provider_details():
    t, stu = user(), user(UserRole.STUDENT)
    lesson = uuid.uuid4()
    s = submission(stu, lesson)
    rel = Rel(owned={(str(t.id), str(lesson))}, enrolled={(str(stu.id), str(lesson))})
    idem = Idem()
    failing = Exec(fail=ExecutionFailed("ConnectError host.docker.internal:11434 secret-token", run_id="r", correlation_id="c", quota_refunded=True))
    with pytest.raises(HTTPException) as e:
        call(Db(s), t, s, rel=rel, ex=failing, idem=idem)
    assert code(e.value) == (502, "scoring_failed") and "11434" not in str(e.value.detail) and "secret" not in str(e.value.detail)
    assert idem.keys == set()
    with pytest.raises(HTTPException) as e:
        call(Db(s), t, s, rel=rel, ex=Exec(fail=SelectionError("not_active", "Mô hình chưa được phê duyệt để phục vụ.")), idem=idem)
    assert code(e.value) == (409, "not_active") and idem.keys == set()
    with pytest.raises(HTTPException) as e:
        call(Db(s), t, s, rel=rel, ex=Exec(fail=SelectionError("unknown_model", "x")), idem=idem)
    assert code(e.value) == (422, "unknown_model")
    with pytest.raises(HTTPException) as e:
        call(Db(s), t, s, rel=rel, ex=Exec(fail=HTTPException(429, "limit")), idem=idem)
    assert e.value.status_code == 429 and idem.keys == set()
    assert call(Db(s), t, s, rel=rel, idem=idem).run_id == "run-1"


def test_flag_dependency_chain():
    assert not AiScoringFlags(False, True, True, True, True).can_teacher_rescore
    assert not AiScoringFlags(True, True, True, False, True).can_share_free_topic
    assert AiScoringFlags(True, True, True, True, True).can_share_free_topic
    assert not AiScoringFlags(False, False, False, False, False).can_select_model


def test_prompt_identity_is_derived_from_the_running_code_and_is_stable():
    a, b = svc.prompt_identity(), svc.prompt_identity()
    assert a == b and all(len(a[k]) == 64 for k in ("prompt_hash", "schema_hash", "contract_hash"))


# ---- O-12: student visibility of teacher re-scores
def _run_row():
    from datetime import UTC, datetime
    return SimpleNamespace(
        completed_at=datetime(2026, 11, 14, tzinfo=UTC), id="run", correlation_id="corr", user_id="teacher-secret", actual_model_digest="d" * 64, actual_model_ref="qwen3:8b",
        quota_charged=True, error="ConnectError 11434", model_option_id="speaking-8b",
        evaluation={"overall_score": 61, "max_score": 100, "rubric_breakdown": [{"category": "content"}], "overall_feedback": "ok", "suggestions": ["x"], "corrected_version": "private"})


def test_student_projection_is_a_whitelist_and_labels_the_result_as_a_teacher_rescore():
    v = svc.student_view_of_run(_run_row())
    assert v["kind"] == "teacher_rescore" and v["isOfficialGrade"] is False and v["label"] == svc.STUDENT_RESCORE_LABEL and v["overallScore"] == 61
    assert set(v) == {"kind", "label", "isOfficialGrade", "completedAt", "overallScore", "maxScore", "rubricBreakdown", "overallFeedback", "suggestions", "scoringVersion", "scoring"}   # final integration: the scoring version and the (anonymous) exact_match_v2 breakdown, nothing else
    blob = repr(list(v.values()))
    for secret in ("teacher-secret", "corr", "qwen3", "11434", "d" * 64, "private"):
        assert secret not in blob, secret


def test_student_can_list_only_rescores_of_their_own_submission_and_only_when_enabled():
    stu, other = user(UserRole.STUDENT), user(UserRole.STUDENT)
    s = submission(stu)

    class Res:
        def all(self):
            return [_run_row()]

    class D(Db):
        async def execute(self, *a, **k):
            self.executed += 1
            return Res()

    out = asyncio.run(svc.list_rescores_for_student(D(s), student=stu, submission_id=s.id, flags=ALL_ON))
    assert len(out) == 1 and out[0]["kind"] == "teacher_rescore"
    for who in (other, user(UserRole.TEACHER)):
        with pytest.raises(HTTPException) as e:
            asyncio.run(svc.list_rescores_for_student(D(s), student=who, submission_id=s.id, flags=ALL_ON))
        assert code(e.value) == (404, "not_found")
    with pytest.raises(HTTPException) as e:
        asyncio.run(svc.list_rescores_for_student(D(s), student=stu, submission_id=s.id, flags=AiScoringFlags(True, True, True, False, False)))
    assert code(e.value) == (404, "feature_disabled")


def test_a_concurrent_duplicate_run_is_a_409_with_the_key_released_not_a_500():
    from app.services.speaking.scoring_execution import RunConflict
    t, stu = user(), user(UserRole.STUDENT)
    lesson = uuid.uuid4()
    s = submission(stu, lesson)
    rel = Rel(owned={(str(t.id), str(lesson))}, enrolled={(str(stu.id), str(lesson))})
    idem = Idem()
    with pytest.raises(HTTPException) as e:
        call(Db(s), t, s, rel=rel, ex=Exec(fail=RunConflict("rescore_in_progress")), idem=idem)
    assert code(e.value) == (409, "rescore_in_progress") and idem.keys == set()
