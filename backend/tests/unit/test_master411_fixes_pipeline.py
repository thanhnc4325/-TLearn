"""Master 4.1.1 fixes B and C on the LEGACY Student scoring path (no model option), exercised through the real `process_speaking_submission` with only its I/O edges replaced
(storage, ffmpeg, Vosk, the LLM call, Redis). The Redis quota is a small STATEFUL fake (INCR / floored decrement), so the tests assert the resulting COUNTER, not just that a mock was called.
  B  a student-visible `processing_error` never carries provider URLs / hosts / paths: user-authored messages pass, everything else becomes one generic text; the detail stays in the log.
  C  a system-caused failure after the charge returns the charged unit exactly once (failure, plausibility rejection, cancellation, retry, duplicate callback, concurrent failures);
     nothing is refunded when nothing was charged (validation, silence, short transcript, over-limit 429)."""
import asyncio
import logging
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.models.enums import SpeakingSubmissionStatus, UserRole
from app.services.ai.ollama_chat_provider import OllamaChatError
from app.services.speaking import pipeline
from app.services.speaking.audio_processing import AudioProcessingError, SilentAudioError
from app.services.speaking.pipeline import _QuotaCharge, process_speaking_submission
from app.services.speaking.user_errors import GENERIC_PROCESSING_ERROR, UserFacingError, user_safe_processing_error
from app.services.speaking.vosk_transcription_service import TranscriptResult, TranscriptWord
from tests.unit.test_scoring_execution import make_eval
from tests.unit.test_speaking_pipeline_selectable import _db, _sub

LONG = TranscriptResult(text=" ".join(["word"] * 40), words=[TranscriptWord(word="word", start=0.0, end=0.4, confidence=0.9) for _ in range(40)])
SHORT = TranscriptResult(text="hello", words=[TranscriptWord(word="hello", start=0.0, end=0.4, confidence=0.9)])
URL = "http://host.docker.internal:11434"


class FakeQuota:
    """INCR-then-check like core.rate_limit.check_and_increment_ai_quota; refund = atomic decrement floored at zero, like refund_ai_quota."""

    def __init__(self, used: int = 0, limit: int = 50) -> None:
        self.n, self.limit, self.charges, self.refunds = used, limit, 0, 0

    async def charge(self, user_id: str) -> str:
        self.n += 1
        self.charges += 1
        if self.n > self.limit:
            raise HTTPException(status_code=429, detail="Bạn đã đạt giới hạn 50 câu hỏi AI hôm nay. Vui lòng thử lại vào ngày mai.")
        return "ai_quota:test"

    async def refund(self, reservation: str) -> bool:
        await asyncio.sleep(0)                      # a real Redis round trip yields: lets concurrent callers interleave
        self.refunds += 1
        self.n = max(0, self.n - 1)
        return True


def _run(sub, quota, *, evaluation=None, evaluate_exc=None, transcript=LONG, normalize_exc=None, validate_exc=None):
    db = _db(sub, UserRole.STUDENT)
    legacy = AsyncMock(return_value=evaluation) if evaluate_exc is None else AsyncMock(side_effect=evaluate_exc)
    norm = AsyncMock(return_value=b"wav") if normalize_exc is None else AsyncMock(side_effect=normalize_exc)
    val = MagicMock(return_value=None) if validate_exc is None else MagicMock(side_effect=validate_exc)
    with patch("app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw"), \
         patch("app.services.speaking.pipeline.normalize_to_wav", norm), \
         patch("app.services.speaking.pipeline.validate_normalized_audio", val), \
         patch("app.services.speaking.pipeline.wav_duration_seconds", return_value=2.0), \
         patch("app.services.speaking.pipeline.transcribe", AsyncMock(return_value=transcript)), \
         patch("app.services.speaking.pipeline.evaluate_speaking", legacy), \
         patch("app.services.speaking.pipeline.get_ollama_chat_provider", MagicMock()), \
         patch("app.services.speaking.pipeline._record_rejected_legacy_run", AsyncMock()), \
         patch("app.services.speaking.pipeline.check_and_increment_ai_quota", AsyncMock(side_effect=quota.charge)), \
         patch("app.services.speaking.pipeline.refund_ai_quota", AsyncMock(side_effect=quota.refund)):
        asyncio.run(process_speaking_submission(db, submission_id=sub.id))
    return legacy


# ----------------------------------------------------------------------------------------------- B: safe student-visible errors
@pytest.mark.parametrize("exc", [OllamaChatError(f"Could not connect to Ollama at {URL}"), ValueError("relation \"speaking_submissions\" does not exist /var/lib/x"),
                                 RuntimeError("Traceback (most recent call last) 127.0.0.1:5432"), ConnectionError("[Errno 111] host.docker.internal")])
def test_infrastructure_errors_become_one_generic_message(exc):
    msg = user_safe_processing_error(exc)
    assert msg == GENERIC_PROCESSING_ERROR
    assert not any(t in msg for t in ("Ollama", "http", "host", "11434", "127.0.0.1", "relation", "Traceback", "/var"))


def test_authored_student_messages_and_the_quota_429_pass_through():
    assert user_safe_processing_error(UserFacingError("Nội dung ghi âm quá ngắn.")) == "Nội dung ghi âm quá ngắn."
    assert user_safe_processing_error(HTTPException(429, detail="Bạn đã đạt giới hạn")) == "Bạn đã đạt giới hạn"
    assert user_safe_processing_error(HTTPException(500, detail="internal http://x")) == GENERIC_PROCESSING_ERROR   # only the 429 text is authored for the student


def test_provider_outage_is_stored_generic_but_logged_in_full(caplog):
    sub, quota = _sub(), FakeQuota()
    with caplog.at_level(logging.ERROR, logger=pipeline.logger.name):
        _run(sub, quota, evaluate_exc=OllamaChatError(f"Could not connect to Ollama at {URL}"))
    assert sub.status == SpeakingSubmissionStatus.FAILED and sub.evaluation is None
    assert sub.processing_error == GENERIC_PROCESSING_ERROR and "Ollama" not in sub.processing_error and URL not in sub.processing_error
    assert URL in caplog.text                                       # the diagnostic detail is still in the protected backend log


def test_audio_normalization_detail_is_not_shown_to_the_student(caplog):
    sub, quota = _sub(), FakeQuota()
    with caplog.at_level(logging.WARNING, logger=pipeline.logger.name):
        _run(sub, quota, normalize_exc=AudioProcessingError("ffmpeg: /tmp/abc.webm: Invalid data found, command: ffmpeg -i /tmp/abc.webm"))
    assert sub.status == SpeakingSubmissionStatus.FAILED
    assert sub.processing_error == "Không thể xử lý file ghi âm. Vui lòng ghi âm lại và thử lại."
    assert "ffmpeg" not in sub.processing_error and "/tmp" not in sub.processing_error and "/tmp/abc.webm" in caplog.text


# ----------------------------------------------------------------------------------------------- C: quota refund, legacy path
def test_success_charges_once_and_refunds_nothing():
    sub, quota = _sub(), FakeQuota()
    _run(sub, quota, evaluation=make_eval(30, 20, 15, 12))
    assert sub.status == SpeakingSubmissionStatus.COMPLETED and (quota.n, quota.charges, quota.refunds) == (1, 1, 0)


def test_system_failure_refunds_exactly_once_and_the_counter_returns_to_its_start():
    sub, quota = _sub(), FakeQuota(used=7)
    _run(sub, quota, evaluate_exc=OllamaChatError(f"Could not connect to Ollama at {URL}"))
    assert sub.status == SpeakingSubmissionStatus.FAILED and sub.evaluation is None
    assert (quota.n, quota.charges, quota.refunds) == (7, 1, 1)


def test_model_output_that_fails_validation_is_a_system_failure_and_is_refunded_once():
    sub, quota = _sub(), FakeQuota()
    _run(sub, quota, evaluate_exc=ValueError("model returned invalid JSON"))
    assert sub.status == SpeakingSubmissionStatus.FAILED and (quota.n, quota.refunds) == (0, 1)


def test_implausible_grade_is_refunded_once_not_twice():
    sub, quota = _sub(), FakeQuota()
    _run(sub, quota, evaluation=make_eval(3.5, 2.5, 3.5, 2.5))           # schema-valid but on an invented small scale
    assert sub.status == SpeakingSubmissionStatus.FAILED and sub.processing_error == "Kết quả chấm điểm không hợp lệ. Vui lòng nộp lại bài."
    assert (quota.n, quota.charges, quota.refunds) == (0, 1, 1)         # the plausibility branch refunded; the outer failure handler did not refund AGAIN


@pytest.mark.parametrize("kw", [dict(transcript=SHORT), dict(validate_exc=SilentAudioError("Audio is empty or silent")), dict(normalize_exc=AudioProcessingError("bad container"))])
def test_user_side_rejections_are_never_charged_and_never_refunded(kw):
    sub, quota = _sub(), FakeQuota(used=3)
    legacy = _run(sub, quota, evaluation=make_eval(30, 20, 15, 12), **kw)
    assert sub.status == SpeakingSubmissionStatus.FAILED and legacy.await_count == 0
    assert (quota.n, quota.charges, quota.refunds) == (3, 0, 0)         # rejected BEFORE the charge: the student keeps exactly what they had


def test_over_limit_is_a_429_with_a_student_message_and_no_refund():
    sub, quota = _sub(), FakeQuota(used=50)
    _run(sub, quota, evaluation=make_eval(30, 20, 15, 12))
    assert sub.status == SpeakingSubmissionStatus.FAILED and sub.processing_error.startswith("Bạn đã đạt giới hạn")
    assert quota.refunds == 0                                            # an over-limit rejection is the student's own limit: nothing to give back


def test_cancellation_after_the_charge_refunds_once_and_still_propagates():
    sub, quota = _sub(), FakeQuota()
    with pytest.raises(asyncio.CancelledError):
        _run(sub, quota, evaluate_exc=asyncio.CancelledError())
    assert sub.status == SpeakingSubmissionStatus.FAILED and (quota.n, quota.charges, quota.refunds) == (0, 1, 1)


def test_retry_charges_again_and_a_later_success_costs_exactly_one_unit():
    sub, quota = _sub(), FakeQuota()
    for _ in range(2):                                                    # the same job delivered twice, both fail: each charge is returned once
        sub.status = SpeakingSubmissionStatus.PROCESSING
        _run(sub, quota, evaluate_exc=OllamaChatError("down"))
    assert (quota.n, quota.charges, quota.refunds) == (0, 2, 2)
    sub.status = SpeakingSubmissionStatus.PROCESSING
    _run(sub, quota, evaluation=make_eval(30, 20, 15, 12))                # the retry succeeds
    assert sub.status == SpeakingSubmissionStatus.COMPLETED and (quota.n, quota.charges, quota.refunds) == (1, 3, 2)


def test_duplicate_and_concurrent_callbacks_on_one_charge_refund_once():
    async def go():
        calls = AsyncMock(return_value=True)
        with patch("app.services.speaking.pipeline.refund_ai_quota", calls):
            c = _QuotaCharge()
            assert await c.refund() is False                              # nothing charged yet
            c.hold("ai_quota:k")
            results = await asyncio.gather(*[c.refund() for _ in range(25)])   # 25 concurrent / duplicated failure callbacks
            return results, calls.await_count, await c.refund()
    results, awaited, late = asyncio.run(go())
    assert results.count(True) == 1 and awaited == 1 and late is False


def test_concurrent_failures_of_one_student_each_return_their_own_unit_never_below_zero():
    async def go():
        quota = FakeQuota(used=0)
        subs = [_sub() for _ in range(10)]
        for s in subs:
            s.user_id = subs[0].user_id                                   # ONE student, ten simultaneous submissions that all fail at the provider
        async def one(sub):
            db = _db(sub, UserRole.STUDENT)
            with patch("app.services.speaking.pipeline.evaluate_speaking", AsyncMock(side_effect=OllamaChatError("busy"))), \
                 patch("app.services.speaking.pipeline.check_and_increment_ai_quota", AsyncMock(side_effect=quota.charge)), \
                 patch("app.services.speaking.pipeline.refund_ai_quota", AsyncMock(side_effect=quota.refund)):
                await process_speaking_submission(db, submission_id=sub.id)
        with patch("app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw"), patch("app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav")), \
             patch("app.services.speaking.pipeline.validate_normalized_audio", MagicMock()), patch("app.services.speaking.pipeline.wav_duration_seconds", return_value=2.0), \
             patch("app.services.speaking.pipeline.transcribe", AsyncMock(return_value=LONG)), patch("app.services.speaking.pipeline.get_ollama_chat_provider", MagicMock()):
            await asyncio.gather(*[one(s) for s in subs])
        return quota, subs
    quota, subs = asyncio.run(go())
    assert all(s.status == SpeakingSubmissionStatus.FAILED and s.processing_error == GENERIC_PROCESSING_ERROR for s in subs)
    assert (quota.charges, quota.refunds, quota.n) == (10, 10, 0)
