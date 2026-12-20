"""The model-selectable path of the speaking pipeline (flag-gated by its callers). Every dependency is mocked; the legacy path is covered by test_speaking_pipeline.py."""
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app.models.enums import SpeakingSubmissionStatus, UserRole
from app.models.speaking import SpeakingSubmission
from app.models.user import User
from app.services.speaking.pipeline import process_speaking_submission
from app.services.speaking.scoring_execution import ActualIdentity, ExecutionFailed, ExecutionResult, RunHandle, RunKind
from app.services.speaking.speaking_evaluation_service import SpeakingEvaluation
from app.services.speaking.vosk_transcription_service import TranscriptResult, TranscriptWord


def _sub(status=SpeakingSubmissionStatus.PROCESSING):
    return SpeakingSubmission(id=uuid.uuid4(), user_id=uuid.uuid4(), lesson_id=None, topic="Weekend", audio_file_path="x/original.webm", status=status, submitted_at=datetime.now(UTC))


def _db(sub, role):
    db = MagicMock()
    owner = SimpleNamespace(id=sub.user_id, role=role)
    db.get = AsyncMock(side_effect=lambda model, pk: sub if model is SpeakingSubmission else owner if model is User else None)
    db.commit, db.rollback = AsyncMock(), AsyncMock()
    return db


def _evaluation():
    from app.services.speaking.speaking_evaluation_service import SpeakingRubricItem
    items = [SpeakingRubricItem(category=c, score=s, max_score=m, feedback="ok") for c, s, m in (("content", 40, 40), ("grammar", 25, 25), ("vocabulary", 20, 20), ("fluency", 15, 15))]
    return SpeakingEvaluation(overall_score=100, max_score=100, rubric_breakdown=items, overall_feedback="Good.", grammar_notes=[], vocabulary_notes=[], fluency_notes=[],
                              corrected_version="x", strengths=[], suggestions=[])


TRANSCRIPT = TranscriptResult(text="hello world today", words=[TranscriptWord(word="hello", start=0.0, end=0.4, confidence=0.3), TranscriptWord(word="world", start=0.4, end=0.8, confidence=0.9)])


def _run(db, sub, *, svc, option="speaking-8b", kind=None, legacy=None):
    legacy = legacy or AsyncMock()
    with patch("app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw"), \
         patch("app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav")), \
         patch("app.services.speaking.pipeline.validate_normalized_audio", MagicMock(return_value=None)), \
         patch("app.services.speaking.pipeline.wav_duration_seconds", return_value=2.0), \
         patch("app.services.speaking.pipeline.transcribe", AsyncMock(return_value=TRANSCRIPT)), \
         patch("app.services.speaking.pipeline.evaluate_speaking", legacy), \
         patch("app.services.speaking.ai_scoring_service.build_execution_service", MagicMock(return_value=svc)) as build:
        import asyncio
        asyncio.run(process_speaking_submission(db, submission_id=sub.id, model_option_id=option, run_kind=kind))
    return build, legacy


class _Svc:
    def __init__(self, fail=None):
        self.requests, self.fail = [], fail

    async def execute(self, req):
        self.requests.append(req)
        if self.fail:
            raise self.fail
        ident = ActualIdentity("qwen3-8b", "v", "v1", "qwen3:8b", "d" * 64, "c" * 64, req.option_id or "")
        return ExecutionResult(RunHandle("r", "c"), req.kind, _evaluation(), ident, True, 5)


def test_student_original_uses_the_shared_execution_path_not_the_legacy_call():
    sub = _sub()
    svc = _Svc()
    build, legacy = _run(_db(sub, UserRole.STUDENT), sub, svc=svc)
    r = svc.requests[0]
    assert (r.kind, r.option_id, r.quota_user_id, r.refund_on_failure) == (RunKind.ORIGINAL, "speaking-8b", str(sub.user_id), False), "legacy Student quota semantics"
    assert r.low_confidence_words == ["hello"] and r.transcript_text == "hello world today"
    legacy.assert_not_called()
    assert build.call_args.kwargs["fresh_digest"] is True
    assert sub.status == SpeakingSubmissionStatus.COMPLETED and sub.evaluation["overall_score"] == 100


def test_teacher_self_is_charged_to_the_teacher_with_refund_on_failure():
    sub = _sub()
    svc = _Svc()
    _run(_db(sub, UserRole.TEACHER), sub, svc=svc, kind="teacher_self")
    r = svc.requests[0]
    assert (r.kind, r.quota_user_id, r.refund_on_failure) == (RunKind.TEACHER_SELF, str(sub.user_id), True)
    assert sub.status == SpeakingSubmissionStatus.COMPLETED


def test_a_duplicate_or_retried_job_for_a_finished_submission_does_nothing():
    sub = _sub(SpeakingSubmissionStatus.COMPLETED)
    svc = _Svc()
    build, legacy = _run(_db(sub, UserRole.STUDENT), sub, svc=svc)
    assert svc.requests == [] and sub.status == SpeakingSubmissionStatus.COMPLETED
    build.assert_not_called()
    legacy.assert_not_called()


def test_execution_failure_marks_failed_keeps_the_transcript_and_does_not_raise():
    sub = _sub()
    svc = _Svc(fail=ExecutionFailed("model returned invalid JSON", run_id="r", correlation_id="c", quota_refunded=True))
    _run(_db(sub, UserRole.TEACHER), sub, svc=svc, kind="teacher_self")
    assert sub.status == SpeakingSubmissionStatus.FAILED and sub.transcript_text == "hello world today" and sub.evaluation is None
    assert "invalid JSON" not in sub.processing_error and "ExecutionFailed" not in sub.processing_error, "provider detail must not reach the student-visible error"
    assert sub.processing_error.startswith("Chấm điểm bằng AI không thành công")


def test_kind_must_match_the_owner_role_and_a_rescore_never_runs_through_the_pipeline():
    for role, kind in ((UserRole.TEACHER, None), (UserRole.STUDENT, "teacher_self"), (UserRole.TEACHER, "teacher_rescore")):
        sub = _sub()
        svc = _Svc()
        _run(_db(sub, role), sub, svc=svc, kind=kind)
        assert svc.requests == [] and sub.status == SpeakingSubmissionStatus.FAILED, (role, kind)


def test_a_model_that_became_ineligible_gives_a_fixed_user_safe_message_and_a_run_conflict_is_not_a_crash():
    from app.services.ai.model_selection import SelectionError
    from app.services.speaking.scoring_execution import RunConflict
    for fail, expect in ((SelectionError("stale_digest", "Phiên bản mô hình đã thay đổi so với bản đã phê duyệt."), "Phiên bản mô hình đã thay đổi"), (RunConflict("primary_run_exists"), "đang được chấm")):
        sub = _sub()
        _run(_db(sub, UserRole.STUDENT), sub, svc=_Svc(fail=fail))
        assert sub.status == SpeakingSubmissionStatus.FAILED and expect in sub.processing_error
