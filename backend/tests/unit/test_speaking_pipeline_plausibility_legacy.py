"""The legacy Student path (no model option) also refuses a schema-valid grade on an invented small scale: FAILED, fixed user-safe message, nothing persisted as a result."""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from app.models.enums import SpeakingSubmissionStatus, UserRole
from app.services.speaking.pipeline import process_speaking_submission
from app.services.speaking.vosk_transcription_service import TranscriptResult, TranscriptWord
from tests.unit.test_scoring_execution import make_eval
from tests.unit.test_speaking_pipeline_selectable import _db, _sub

LONG = TranscriptResult(text=" ".join(["word"] * 40), words=[TranscriptWord(word="word", start=0.0, end=0.4, confidence=0.9) for _ in range(40)])


def _run(evaluation):
    sub = _sub()
    db = _db(sub, UserRole.STUDENT)
    legacy = AsyncMock(return_value=evaluation)
    with patch("app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw"), \
         patch("app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav")), \
         patch("app.services.speaking.pipeline.validate_normalized_audio", MagicMock(return_value=None)), \
         patch("app.services.speaking.pipeline.wav_duration_seconds", return_value=2.0), \
         patch("app.services.speaking.pipeline.transcribe", AsyncMock(return_value=LONG)), \
         patch("app.services.speaking.pipeline.evaluate_speaking", legacy),          patch("app.services.speaking.pipeline.check_and_increment_ai_quota", AsyncMock(return_value="k")),          patch("app.services.speaking.pipeline.refund_ai_quota", AsyncMock(return_value=True)):
        asyncio.run(process_speaking_submission(db, submission_id=sub.id))
    return sub, legacy


def test_small_scale_grade_fails_the_submission_with_a_safe_message_and_stores_no_result():
    sub, legacy = _run(make_eval(3.5, 2.5, 3.5, 2.5))
    assert legacy.await_count == 1
    assert sub.status == SpeakingSubmissionStatus.FAILED
    assert sub.evaluation is None
    assert sub.processing_error == "Kết quả chấm điểm không hợp lệ. Vui lòng nộp lại bài."
    assert "implausible" not in sub.processing_error and "total=" not in sub.processing_error


def test_a_plausible_grade_still_completes():
    sub, _ = _run(make_eval(30, 20, 15, 12))
    assert sub.status == SpeakingSubmissionStatus.COMPLETED and sub.evaluation["overall_score"] == 77
