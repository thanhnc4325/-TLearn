"""Master 3 policy: a grade rejected as implausible BEFORE it is stored returns the daily quota unit exactly once (both scoring paths);
a valid short answer and a legitimately low grade are never rejected; every other failure keeps its previous quota semantics."""
import asyncio
import dataclasses
import logging
from types import SimpleNamespace

import pytest

from app.models.enums import SpeakingSubmissionStatus, UserRole
from app.services.speaking.scoring_execution import ExecutionFailed
from app.services.speaking.scoring_plausibility import assess
from tests.unit.test_scoring_execution import Quota, build, make_eval, req, run

LONG = " ".join(["word"] * 40)
SHORT = "I like rice"
STUDENT = dataclasses.replace(req(), refund_on_failure=False, transcript_text=LONG, low_confidence_words=[])   # legacy Student quota semantics


def _scorer(*scores):
    async def s(**kw):
        return make_eval(*scores)
    return s


# ---- option-based path -------------------------------------------------------------------------------------------------------------------------------
def test_student_option_path_refunds_exactly_once_when_the_grade_is_rejected_before_storage():
    svc, q, s, _ = build(_scorer(3.5, 2.5, 3.5, 2.5))
    with pytest.raises(ExecutionFailed) as e:
        run(svc.execute(STUDENT))
    assert q.charged == ["stu"] and q.refunded == ["res:stu:1"] and e.value.quota_refunded is True
    assert not s.completed and len(s.failed) == 1 and s.failed[0][2] is True


def test_a_failed_refund_is_reported_as_not_refunded_and_never_retried():
    svc, q, s, _ = build(_scorer(3.5, 2.5, 3.5, 2.5), quota=Quota(refund_ok=False))
    with pytest.raises(ExecutionFailed) as e:
        run(svc.execute(STUDENT))
    assert len(q.refunded) == 1 and e.value.quota_refunded is False and s.failed[0][2] is False


def test_other_scoring_failures_keep_the_legacy_student_semantics_no_refund():
    async def boom(**kw):
        raise ValueError("model returned invalid JSON")      # malformed JSON from the provider
    svc, q, s, _ = build(boom)
    with pytest.raises(ExecutionFailed):
        run(svc.execute(STUDENT))
    assert q.charged == ["stu"] and q.refunded == []


def test_a_valid_short_answer_with_a_low_grade_is_stored_and_not_refunded():
    svc, q, s, _ = build(_scorer(3.5, 2.5, 3.5, 2.5))
    r = run(svc.execute(dataclasses.replace(STUDENT, transcript_text=SHORT)))
    assert s.completed and q.refunded == [] and r.evaluation.overall_score == 12.0


def test_a_legitimately_low_grade_is_stored_unchanged():
    svc, q, s, _ = build(_scorer(6, 3, 2, 2))
    r = run(svc.execute(STUDENT))
    assert s.completed and q.refunded == [] and [i.score for i in r.evaluation.rubric_breakdown] == [6, 3, 2, 2]


def test_the_signature_without_recognition_evidence_is_stored_unchanged_with_a_warning(caplog):
    svc, q, s, _ = build(_scorer(3.5, 2.5, 3.5, 2.5))
    unknown = dataclasses.replace(STUDENT, low_confidence_words=[f"w{i}" for i in range(20)])   # half of the words low-confidence
    with caplog.at_level(logging.WARNING):
        r = run(svc.execute(unknown))
    assert s.completed and q.refunded == [] and r.evaluation.overall_score == 12.0
    assert any("low_total_unverified" in m for m in caplog.messages) and not any("word" in m for m in caplog.messages)


def test_a_worker_retry_is_a_new_attempt_with_its_own_charge_and_its_own_single_refund():
    svc, q, s, _ = build(_scorer(3.5, 2.5, 3.5, 2.5))
    for _ in range(2):
        with pytest.raises(ExecutionFailed):
            run(svc.execute(STUDENT))
    assert q.charged == ["stu", "stu"] and q.refunded == ["res:stu:1", "res:stu:2"] and len(set(q.refunded)) == 2


def test_concurrent_rejections_refund_each_reservation_exactly_once():
    svc, q, s, _ = build(_scorer(3.5, 2.5, 3.5, 2.5))

    async def go():
        return await asyncio.gather(*[svc.execute(STUDENT) for _ in range(8)], return_exceptions=True)

    out = run(go())
    assert all(isinstance(x, ExecutionFailed) for x in out)
    assert len(q.charged) == 8 and sorted(q.refunded) == sorted(f"res:stu:{i}" for i in range(1, 9)) and len(set(q.refunded)) == 8


# ---- structural (hard) findings: never accepted, never repaired ---------------------------------------------------------------------------------------
def _it(cat, score, mx, fb="ok"):
    return SimpleNamespace(category=cat, score=score, max_score=mx, feedback=fb)


def _ev(items, total=None):
    return SimpleNamespace(rubric_breakdown=items, overall_feedback="ok", overall_score=sum(i.score for i in items) if total is None else total)


GOOD = [_it("content", 30, 40), _it("grammar", 20, 25), _it("vocabulary", 15, 20), _it("fluency", 12, 15)]


def test_wrong_max_score_is_a_hard_rejection():
    bad = [_it("content", 3.5, 4), *GOOD[1:]]
    assert assess(_ev(bad), LONG).code == "wrong_max_score"


def test_a_missing_category_is_a_hard_rejection():
    assert assess(_ev(GOOD[:3]), LONG).code == "incomplete_rubric"


def test_a_duplicated_category_is_a_hard_rejection():
    assert assess(_ev([*GOOD[:3], _it("grammar", 20, 25)]), LONG).code == "incomplete_rubric"


def test_a_total_that_does_not_match_the_categories_is_a_hard_rejection():
    assert assess(_ev(GOOD, total=99), LONG).code == "total_mismatch"


def test_a_score_above_its_maximum_is_a_hard_rejection():
    bad = [_it("content", 41, 40), *GOOD[1:]]
    assert assess(_ev(bad), LONG).code == "score_out_of_range"


# ---- legacy Student pipeline -----------------------------------------------------------------------------------------------------------------------
def _pipeline(evaluation, *, words=40, low_conf=None, persistence=False, refund_result=True):
    from unittest.mock import AsyncMock, MagicMock, patch

    from app.core.ai_scoring_flags import AiScoringFlags
    from app.services.speaking.pipeline import process_speaking_submission
    from app.services.speaking.vosk_transcription_service import TranscriptResult, TranscriptWord
    from tests.unit.test_speaking_pipeline_selectable import _db, _sub

    sub = _sub()
    db = _db(sub, UserRole.STUDENT)
    db.execute = AsyncMock()
    n_low = low_conf or 0
    tr = TranscriptResult(text=" ".join(["word"] * words), words=[TranscriptWord(word="word", start=0.0, end=0.4, confidence=0.1 if i < n_low else 0.9) for i in range(words)])
    legacy, charge, refund = AsyncMock(return_value=evaluation), AsyncMock(return_value="ai_quota:u:2026-11-14"), AsyncMock(return_value=refund_result)
    flags = AiScoringFlags(run_persistence=persistence, model_selection=False, teacher_self_scoring=False, teacher_rescore=False, free_topic_sharing=False)
    with patch("app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw"), \
         patch("app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav")), \
         patch("app.services.speaking.pipeline.validate_normalized_audio", MagicMock(return_value=None)), \
         patch("app.services.speaking.pipeline.wav_duration_seconds", return_value=2.0), \
         patch("app.services.speaking.pipeline.transcribe", AsyncMock(return_value=tr)), \
         patch("app.services.speaking.pipeline.evaluate_speaking", legacy), \
         patch("app.services.speaking.pipeline.check_and_increment_ai_quota", charge), \
         patch("app.services.speaking.pipeline.refund_ai_quota", refund), \
         patch("app.services.speaking.pipeline.get_flags", MagicMock(return_value=flags)):
        asyncio.run(process_speaking_submission(db, submission_id=sub.id))
    return sub, db, legacy, charge, refund


def test_legacy_rejection_refunds_the_reservation_once_stores_no_grade_and_records_the_state():
    sub, db, legacy, charge, refund = _pipeline(make_eval(3.5, 2.5, 3.5, 2.5), persistence=True)
    assert charge.await_count == 1 and legacy.await_args.kwargs["charge_quota"] is False
    refund.assert_awaited_once_with("ai_quota:u:2026-11-14")
    assert sub.status == SpeakingSubmissionStatus.FAILED and sub.evaluation is None
    assert sub.processing_error == "Kết quả chấm điểm không hợp lệ. Vui lòng nộp lại bài."
    insert = [c for c in db.execute.await_args_list if "speaking_evaluation_runs" in str(c.args[0])]
    assert len(insert) == 1 and insert[0].args[1]["r"] is True and insert[0].args[1]["e"] == "implausible_evaluation:suspect_small_scale" and insert[0].args[1]["k"] == "original"


def test_legacy_rejection_records_a_refund_that_the_limiter_could_not_perform():
    _, db, _, _, refund = _pipeline(make_eval(3.5, 2.5, 3.5, 2.5), persistence=True, refund_result=False)
    refund.assert_awaited_once()
    assert db.execute.await_args_list[0].args[1]["r"] is False


def test_legacy_without_the_persistence_migration_still_refunds_but_writes_no_run_row():
    _, db, _, _, refund = _pipeline(make_eval(3.5, 2.5, 3.5, 2.5), persistence=False)
    refund.assert_awaited_once()
    assert db.execute.await_count == 0


def test_legacy_valid_grade_is_stored_and_the_quota_stays_charged():
    sub, db, _, charge, refund = _pipeline(make_eval(30, 20, 15, 12))
    assert sub.status == SpeakingSubmissionStatus.COMPLETED and charge.await_count == 1 and refund.await_count == 0


def test_legacy_short_valid_answer_with_a_low_grade_is_stored():
    sub, _, _, _, refund = _pipeline(make_eval(3.5, 2.5, 3.5, 2.5), words=6)
    assert sub.status == SpeakingSubmissionStatus.COMPLETED and sub.evaluation["overall_score"] == 12.0 and refund.await_count == 0


def test_legacy_legitimately_poor_recognition_is_not_rejected_even_with_a_tiny_total():
    sub, _, _, _, refund = _pipeline(make_eval(3.5, 2.5, 3.5, 2.5), words=40, low_conf=30)
    assert sub.status == SpeakingSubmissionStatus.COMPLETED and refund.await_count == 0
