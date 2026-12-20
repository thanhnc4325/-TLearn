"""Unit tests for the speaking submission pipeline orchestrator — every
external dependency (storage, ffmpeg, Vosk, Gemini, DB) is mocked. Asserts
that ANY ordinary failure at ANY stage lands the submission in FAILED with
a processing_error, and that the pipeline never raises for one (matching
the established ingestion_service pattern) and never fabricates a
transcript or evaluation on a failure path. The one deliberate exception
is a real asyncio cancellation (see
test_pipeline_marks_failed_and_still_propagates_on_cancellation), which
must still mark FAILED but IS allowed to propagate."""

import asyncio
import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.enums import SpeakingSubmissionStatus
from app.models.speaking import SpeakingSubmission
from app.models.speaking_content import SpeakingReferenceSentence
from app.services.speaking.audio_processing import AudioProcessingError, SilentAudioError
from app.services.speaking.pipeline import process_speaking_submission
from app.services.speaking.speaking_evaluation_service import SpeakingEvaluation
from app.services.speaking.vosk_transcription_service import (
    TranscriptResult,
    TranscriptWord,
    VoskTranscriptionError,
)

# Each test's `patch("app.services.speaking.pipeline.get_ollama_chat_provider", ...)`
# below targets the name as bound in pipeline.py's own module namespace
# (pipeline.py imports it at module level), matching this file's existing
# convention of patching every other pipeline dependency the same way.


@pytest.fixture(autouse=True)
def _no_redis_quota():
    """The legacy path now charges the daily AI quota in the pipeline (so a rejected grade can be refunded once); these unit tests must not reach a real Redis."""
    with patch("app.services.speaking.pipeline.check_and_increment_ai_quota", AsyncMock(return_value="ai_quota:test")),          patch("app.services.speaking.pipeline.refund_ai_quota", AsyncMock(return_value=True)):
        yield


def _make_submission(**overrides) -> SpeakingSubmission:
    defaults = dict(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        lesson_id=None,
        topic="My weekend",
        audio_file_path="speaking/u/s/original.webm",
        status=SpeakingSubmissionStatus.PROCESSING,
        submitted_at=datetime.now(UTC),
    )
    defaults.update(overrides)
    return SpeakingSubmission(**defaults)


def _mock_db(submission: SpeakingSubmission) -> MagicMock:
    db = MagicMock()
    db.get = AsyncMock(return_value=submission)
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    return db


def _mock_db_with_real_rollback_semantics(submission: SpeakingSubmission) -> MagicMock:
    """A bare AsyncMock rollback is a no-op and hides a real bug: with a real
    SQLAlchemy AsyncSession, rollback() expires every attribute changed since
    the last commit, reverting it to its last-committed value — confirmed via
    real E2E (Gemini 503 after a real, successful Vosk transcription wiped
    transcript_text/transcript_words/duration_seconds back to NULL). This
    mock reproduces that reversion instead of pretending rollback is free."""
    snapshot = {
        "transcript_text": submission.transcript_text,
        "transcript_words": submission.transcript_words,
        "duration_seconds": submission.duration_seconds,
        "evaluation": submission.evaluation,
        "status": submission.status,
        "processing_error": submission.processing_error,
    }

    async def _rollback() -> None:
        for field, value in snapshot.items():
            setattr(submission, field, value)

    db = MagicMock()
    db.get = AsyncMock(return_value=submission)
    db.commit = AsyncMock()
    db.rollback = AsyncMock(side_effect=_rollback)
    return db


def _make_evaluation(**overrides) -> SpeakingEvaluation:
    rubric_breakdown = overrides.pop(
        "rubric_breakdown",
        [
            {"category": "content", "score": 40, "max_score": 40, "feedback": "x"},
            {"category": "grammar", "score": 25, "max_score": 25, "feedback": "x"},
            {"category": "vocabulary", "score": 20, "max_score": 20, "feedback": "x"},
            {"category": "fluency", "score": 15, "max_score": 15, "feedback": "x"},
        ],
    )
    overall_score = overrides.pop(
        "overall_score", sum(item["score"] for item in rubric_breakdown)
    )
    defaults = dict(
        overall_score=overall_score,
        max_score=100,
        rubric_breakdown=rubric_breakdown,
        overall_feedback="Good.",
        grammar_notes=[],
        vocabulary_notes=[],
        fluency_notes=[],
        corrected_version="Corrected.",
        strengths=[],
        suggestions=[],
    )
    defaults.update(overrides)
    return SpeakingEvaluation(**defaults)


async def test_pipeline_completes_and_persists_transcript_and_evaluation() -> None:
    submission = _make_submission()
    db = _mock_db(submission)
    transcript = TranscriptResult(
        text="hello world today",
        words=[
            TranscriptWord(word="hello", start=0.0, end=0.4, confidence=0.9),
            TranscriptWord(word="world", start=0.4, end=0.8, confidence=0.9),
            TranscriptWord(word="today", start=0.8, end=1.2, confidence=0.9),
        ],
    )
    evaluation = _make_evaluation(overall_feedback="Nice job.")

    with patch(
        "app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw-audio"
    ), patch(
        "app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav-bytes")
    ), patch(
        "app.services.speaking.pipeline.validate_normalized_audio", MagicMock(return_value=None)
    ), patch(
        "app.services.speaking.pipeline.wav_duration_seconds", return_value=3.5
    ), patch(
        "app.services.speaking.pipeline.transcribe", AsyncMock(return_value=transcript)
    ), patch(
        "app.services.speaking.pipeline.evaluate_speaking", AsyncMock(return_value=evaluation)
    ):
        await process_speaking_submission(db, submission_id=submission.id)

    assert submission.status == SpeakingSubmissionStatus.COMPLETED
    assert submission.processing_error is None
    assert submission.transcript_text == "hello world today"
    assert submission.transcript_words == [
        {"word": "hello", "start": 0.0, "end": 0.4, "confidence": 0.9},
        {"word": "world", "start": 0.4, "end": 0.8, "confidence": 0.9},
        {"word": "today", "start": 0.8, "end": 1.2, "confidence": 0.9},
    ]
    assert submission.duration_seconds == 3.5
    assert submission.evaluation["overall_feedback"] == "Nice job."
    assert submission.evaluation["overall_score"] == 100
    db.commit.assert_awaited()


async def test_pipeline_passes_ollama_chat_provider_to_evaluate_speaking() -> None:
    """LOCAL-AI-11C-3: Speaking evaluation must be routed to the local
    Ollama chat provider, explicitly, at this call site — never left to
    evaluate_speaking's own default (Gemini). Same pattern/assertion style
    as test_assignment_service.py's
    test_submit_writing_passes_ollama_chat_provider_to_grade_writing."""
    submission = _make_submission()
    db = _mock_db(submission)
    transcript = TranscriptResult(
        text="hello world today",
        words=[TranscriptWord(word="hello", start=0.0, end=0.4, confidence=0.9)],
    )
    sentinel_provider = object()
    evaluate_speaking_mock = AsyncMock(return_value=_make_evaluation())

    with patch(
        "app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw-audio"
    ), patch(
        "app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav-bytes")
    ), patch(
        "app.services.speaking.pipeline.validate_normalized_audio", MagicMock(return_value=None)
    ), patch(
        "app.services.speaking.pipeline.wav_duration_seconds", return_value=3.5
    ), patch(
        "app.services.speaking.pipeline.transcribe", AsyncMock(return_value=transcript)
    ), patch(
        "app.services.speaking.pipeline.evaluate_speaking", evaluate_speaking_mock
    ), patch(
        "app.services.speaking.pipeline.get_ollama_chat_provider",
        return_value=sentinel_provider,
    ) as get_ollama_chat_provider_mock:
        await process_speaking_submission(db, submission_id=submission.id)

    get_ollama_chat_provider_mock.assert_called_once()
    _, kwargs = evaluate_speaking_mock.call_args
    assert kwargs["chat_provider"] is sentinel_provider
    assert submission.status == SpeakingSubmissionStatus.COMPLETED


async def test_pipeline_marks_failed_when_ffmpeg_normalization_fails() -> None:
    submission = _make_submission()
    db = _mock_db_with_real_rollback_semantics(submission)

    with patch(
        "app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw-audio"
    ), patch(
        "app.services.speaking.pipeline.normalize_to_wav",
        AsyncMock(side_effect=AudioProcessingError("bad codec")),
    ):
        await process_speaking_submission(db, submission_id=submission.id)

    assert submission.status == SpeakingSubmissionStatus.FAILED
    assert submission.processing_error == "Không thể xử lý file ghi âm. Vui lòng ghi âm lại và thử lại." and "normalization" not in submission.processing_error   # fix B: no ffmpeg detail
    assert submission.transcript_text is None
    assert submission.evaluation is None
    db.rollback.assert_awaited()


async def test_pipeline_marks_failed_when_vosk_transcription_fails() -> None:
    submission = _make_submission()
    db = _mock_db_with_real_rollback_semantics(submission)

    with patch(
        "app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw-audio"
    ), patch(
        "app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav-bytes")
    ), patch(
        "app.services.speaking.pipeline.validate_normalized_audio", MagicMock(return_value=None)
    ), patch(
        "app.services.speaking.pipeline.transcribe",
        AsyncMock(side_effect=VoskTranscriptionError("model error")),
    ):
        await process_speaking_submission(db, submission_id=submission.id)

    assert submission.status == SpeakingSubmissionStatus.FAILED
    assert submission.processing_error == "Không thể nhận dạng giọng nói. Vui lòng thử lại." and "Speech-to-text" not in submission.processing_error   # fix B
    assert submission.transcript_text is None
    assert submission.evaluation is None
    db.rollback.assert_awaited()


async def test_pipeline_marks_failed_when_gemini_evaluation_fails() -> None:
    """Real E2E (real Vosk + real Gemini 503) found that a bare-mock
    rollback hid a real bug: a successful Vosk transcript was being wiped by
    db.rollback()'s attribute expiration. This test uses a rollback mock that
    reproduces that expiration, and asserts the transcript survives it."""
    submission = _make_submission()
    db = _mock_db_with_real_rollback_semantics(submission)
    transcript = TranscriptResult(
        text="hello world today",
        words=[
            TranscriptWord(word="hello", start=0.0, end=0.4, confidence=0.9),
            TranscriptWord(word="world", start=0.4, end=0.8, confidence=0.9),
            TranscriptWord(word="today", start=0.8, end=1.2, confidence=0.9),
        ],
    )

    with patch(
        "app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw-audio"
    ), patch(
        "app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav-bytes")
    ), patch(
        "app.services.speaking.pipeline.validate_normalized_audio", MagicMock(return_value=None)
    ), patch(
        "app.services.speaking.pipeline.wav_duration_seconds", return_value=2.0
    ), patch(
        "app.services.speaking.pipeline.transcribe", AsyncMock(return_value=transcript)
    ), patch(
        "app.services.speaking.pipeline.evaluate_speaking",
        AsyncMock(side_effect=RuntimeError("Gemini API error")),
    ):
        await process_speaking_submission(db, submission_id=submission.id)

    assert submission.status == SpeakingSubmissionStatus.FAILED
    assert submission.processing_error == "Hệ thống chấm điểm AI tạm thời không khả dụng. Vui lòng thử lại sau." and "Gemini" not in submission.processing_error   # fix B: provider text stays in the log
    # The transcript Vosk already produced must survive rollback — this is
    # the exact bug found via real E2E.
    assert submission.transcript_text == "hello world today"
    assert submission.transcript_words == [
        {"word": "hello", "start": 0.0, "end": 0.4, "confidence": 0.9},
        {"word": "world", "start": 0.4, "end": 0.8, "confidence": 0.9},
        {"word": "today", "start": 0.8, "end": 1.2, "confidence": 0.9},
    ]
    assert submission.duration_seconds == 2.0
    # Evaluation is never fabricated on a Gemini failure.
    assert submission.evaluation is None
    db.rollback.assert_awaited()


async def test_pipeline_noop_when_submission_not_found() -> None:
    db = MagicMock()
    db.get = AsyncMock(return_value=None)
    db.commit = AsyncMock()
    db.rollback = AsyncMock()

    await process_speaking_submission(db, submission_id=uuid.uuid4())

    db.commit.assert_not_awaited()
    db.rollback.assert_not_awaited()


# --- LOCAL-RAG-11C-2: block grading on empty/too-short transcript, before --
# any AI call -- the transcript itself is still kept, only grading is skipped.


async def test_pipeline_marks_failed_when_transcript_is_empty() -> None:
    submission = _make_submission()
    db = _mock_db_with_real_rollback_semantics(submission)
    transcript = TranscriptResult(text="", words=[])

    with patch(
        "app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw-audio"
    ), patch(
        "app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav-bytes")
    ), patch(
        "app.services.speaking.pipeline.validate_normalized_audio", MagicMock(return_value=None)
    ), patch(
        "app.services.speaking.pipeline.wav_duration_seconds", return_value=1.0
    ), patch(
        "app.services.speaking.pipeline.transcribe", AsyncMock(return_value=transcript)
    ), patch(
        "app.services.speaking.pipeline.evaluate_speaking", AsyncMock()
    ) as evaluate_mock:
        await process_speaking_submission(db, submission_id=submission.id)

    evaluate_mock.assert_not_awaited()
    assert submission.status == SpeakingSubmissionStatus.FAILED
    assert "Không nhận dạng được nội dung nói" in submission.processing_error
    assert submission.transcript_text == ""
    assert submission.evaluation is None


async def test_pipeline_marks_failed_when_transcript_is_too_short() -> None:
    submission = _make_submission()
    db = _mock_db_with_real_rollback_semantics(submission)
    # Below MIN_TRANSCRIPT_WORD_COUNT (3) -- "hi there" is only 2 words.
    transcript = TranscriptResult(
        text="hi there",
        words=[
            TranscriptWord(word="hi", start=0.0, end=0.2, confidence=0.9),
            TranscriptWord(word="there", start=0.2, end=0.5, confidence=0.9),
        ],
    )

    with patch(
        "app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw-audio"
    ), patch(
        "app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav-bytes")
    ), patch(
        "app.services.speaking.pipeline.validate_normalized_audio", MagicMock(return_value=None)
    ), patch(
        "app.services.speaking.pipeline.wav_duration_seconds", return_value=0.5
    ), patch(
        "app.services.speaking.pipeline.transcribe", AsyncMock(return_value=transcript)
    ), patch(
        "app.services.speaking.pipeline.evaluate_speaking", AsyncMock()
    ) as evaluate_mock:
        await process_speaking_submission(db, submission_id=submission.id)

    evaluate_mock.assert_not_awaited()
    assert submission.status == SpeakingSubmissionStatus.FAILED
    assert "quá ngắn để chấm điểm" in submission.processing_error
    # The transcript Vosk produced is still kept even though grading was
    # skipped -- only the evaluation is withheld, never fabricated.
    assert submission.transcript_text == "hi there"
    assert submission.evaluation is None


async def test_pipeline_marks_failed_when_ai_returns_invalid_rubric() -> None:
    """AI output that fails SpeakingEvaluation's own rubric validation (e.g.
    the provider's schema-validation wrapper raising) must never be stored
    as a successful, fabricated grading result."""
    submission = _make_submission()
    db = _mock_db_with_real_rollback_semantics(submission)
    transcript = TranscriptResult(
        text="hello world today",
        words=[TranscriptWord(word="hello", start=0.0, end=0.4, confidence=0.9)],
    )

    with patch(
        "app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw-audio"
    ), patch(
        "app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav-bytes")
    ), patch(
        "app.services.speaking.pipeline.validate_normalized_audio", MagicMock(return_value=None)
    ), patch(
        "app.services.speaking.pipeline.wav_duration_seconds", return_value=2.0
    ), patch(
        "app.services.speaking.pipeline.transcribe", AsyncMock(return_value=transcript)
    ), patch(
        "app.services.speaking.pipeline.evaluate_speaking",
        AsyncMock(
            side_effect=ValueError(
                "Gemini returned a response that did not match the expected schema "
                "(SpeakingEvaluation)."
            )
        ),
    ):
        await process_speaking_submission(db, submission_id=submission.id)

    assert submission.status == SpeakingSubmissionStatus.FAILED
    assert submission.processing_error == "Hệ thống chấm điểm AI tạm thời không khả dụng. Vui lòng thử lại sau." and "schema" not in submission.processing_error   # fix B
    assert submission.evaluation is None


# --- LOCAL-SPEAKUP-P0-FIX: audio-level validation runs before Vosk --------------------------


async def test_pipeline_marks_failed_when_audio_is_silent() -> None:
    """The new audio-level check must reject silent audio BEFORE Vosk is
    ever invoked -- the P0 bug's own hardening: silence is now caught at
    the waveform, independent of whatever Vosk would otherwise do with it."""
    submission = _make_submission()
    db = _mock_db_with_real_rollback_semantics(submission)

    with patch(
        "app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw-audio"
    ), patch(
        "app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav-bytes")
    ), patch(
        "app.services.speaking.pipeline.validate_normalized_audio",
        MagicMock(side_effect=SilentAudioError("Audio is empty or silent (rms=0.000000)")),
    ), patch(
        "app.services.speaking.pipeline.transcribe", AsyncMock()
    ) as transcribe_mock, patch(
        "app.services.speaking.pipeline.evaluate_speaking", AsyncMock()
    ) as evaluate_mock:
        await process_speaking_submission(db, submission_id=submission.id)

    transcribe_mock.assert_not_awaited()
    evaluate_mock.assert_not_awaited()
    assert submission.status == SpeakingSubmissionStatus.FAILED
    assert "im lặng" in submission.processing_error
    assert submission.transcript_text is None
    assert submission.evaluation is None


async def test_pipeline_marks_failed_when_audio_validation_fails_generic() -> None:
    """A non-silence audio-validation failure (e.g. undecodable normalized
    WAV) must also fail cleanly, with its own distinct message, never
    conflated with the silence-specific one."""
    submission = _make_submission()
    db = _mock_db_with_real_rollback_semantics(submission)

    with patch(
        "app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw-audio"
    ), patch(
        "app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav-bytes")
    ), patch(
        "app.services.speaking.pipeline.validate_normalized_audio",
        MagicMock(side_effect=AudioProcessingError("Could not read normalized audio: bad data")),
    ), patch(
        "app.services.speaking.pipeline.transcribe", AsyncMock()
    ) as transcribe_mock:
        await process_speaking_submission(db, submission_id=submission.id)

    transcribe_mock.assert_not_awaited()
    assert submission.status == SpeakingSubmissionStatus.FAILED
    assert submission.processing_error == "File ghi âm không hợp lệ. Vui lòng ghi âm lại và thử lại." and "validation failed" not in submission.processing_error   # fix B


# --- LOCAL-SPEAKUP-P0-FIX: evaluation completeness re-validated before COMPLETED ------------


async def test_pipeline_marks_failed_when_evaluation_payload_is_incomplete() -> None:
    """Defense-in-depth: even if evaluate_speaking() somehow returned an
    object whose dumped JSON is missing required fields (the exact shape
    of the historically-observed P0 bug: a dict with none of
    rubric_breakdown/overall_score/max_score), the pipeline must re-detect
    this and mark FAILED rather than persist it as a successful,
    incomplete COMPLETED result."""
    submission = _make_submission()
    db = _mock_db_with_real_rollback_semantics(submission)
    transcript = TranscriptResult(
        text="hello world today",
        words=[TranscriptWord(word="hello", start=0.0, end=0.4, confidence=0.9)],
    )

    incomplete_evaluation = MagicMock()
    incomplete_evaluation.model_dump.return_value = {
        "strengths": [],
        "suggestions": [],
        "fluency_notes": [],
        "grammar_notes": [],
        "overall_feedback": "Hệ thống chưa ghi nhận được câu trả lời từ bạn.",
        "vocabulary_notes": [],
        "corrected_version": "",
        # Deliberately missing: rubric_breakdown, overall_score, max_score
        # -- matches the historically-observed malformed row exactly.
    }

    with patch(
        "app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw-audio"
    ), patch(
        "app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav-bytes")
    ), patch(
        "app.services.speaking.pipeline.validate_normalized_audio", MagicMock(return_value=None)
    ), patch(
        "app.services.speaking.pipeline.wav_duration_seconds", return_value=2.0
    ), patch(
        "app.services.speaking.pipeline.transcribe", AsyncMock(return_value=transcript)
    ), patch(
        "app.services.speaking.pipeline.evaluate_speaking",
        AsyncMock(return_value=incomplete_evaluation),
    ):
        await process_speaking_submission(db, submission_id=submission.id)

    assert submission.status == SpeakingSubmissionStatus.FAILED
    assert submission.evaluation is None
    # The transcript Vosk already produced is still kept, same as every
    # other post-transcript failure path.
    assert submission.transcript_text == "hello world today"


async def test_pipeline_marks_failed_and_still_propagates_on_cancellation() -> None:
    """LOCAL-SPEAKUP-STABILIZATION: asyncio.CancelledError (what arq's own
    job_timeout=300s default, or a worker shutdown, raises into this task)
    is a BaseException, not caught by `except Exception` -- verified here
    with a REAL asyncio cancellation (asyncio.wait_for's own timeout),
    not a mocked exception type, so this exercises the actual asyncio
    semantics the real code must handle. Before this fix, this scenario
    left the row stuck in PROCESSING with zero commits (confirmed via the
    same technique during this task's own diagnosis)."""
    submission = _make_submission()
    db = _mock_db_with_real_rollback_semantics(submission)
    transcript = TranscriptResult(
        text="hello world today",
        words=[TranscriptWord(word="hello", start=0.0, end=0.4, confidence=0.9)],
    )

    async def _never_completes(*args, **kwargs):
        await asyncio.sleep(100)

    with patch(
        "app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw-audio"
    ), patch(
        "app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav-bytes")
    ), patch(
        "app.services.speaking.pipeline.validate_normalized_audio", MagicMock(return_value=None)
    ), patch(
        "app.services.speaking.pipeline.wav_duration_seconds", return_value=2.0
    ), patch(
        "app.services.speaking.pipeline.transcribe", AsyncMock(return_value=transcript)
    ), patch(
        "app.services.speaking.pipeline.evaluate_speaking", _never_completes
    ):
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(
                process_speaking_submission(db, submission_id=submission.id), timeout=0.2
            )

    # The cancellation must still have been honored (asserted above via
    # pytest.raises) AND the row must not be left stuck in PROCESSING.
    assert submission.status == SpeakingSubmissionStatus.FAILED
    assert "hủy" in submission.processing_error or "thời gian" in submission.processing_error
    db.commit.assert_awaited()


async def test_pipeline_never_raises_on_a_totally_unexpected_exception() -> None:
    """Even an exception type none of the existing except-by-type branches
    specifically name (e.g. a bare OSError from storage) must still be
    caught by the outer handler and produce a FAILED row -- never an
    exception escaping to the arq worker (which would trigger a retry
    policy this pipeline is explicitly designed to never need)."""
    submission = _make_submission()
    db = _mock_db_with_real_rollback_semantics(submission)

    with patch(
        "app.services.speaking.pipeline.storage_service.read_bytes",
        side_effect=OSError("disk read error"),
    ):
        await process_speaking_submission(db, submission_id=submission.id)  # must not raise

    assert submission.status == SpeakingSubmissionStatus.FAILED
    assert submission.processing_error == "Hệ thống chấm điểm AI tạm thời không khả dụng. Vui lòng thử lại sau." and "disk read error" not in submission.processing_error   # fix B: an unexpected exception never reaches the learner


# --- LOCAL-PRONUNCIATION-PROTOTYPE: experimental, feature-flagged stage ---------------------
# All of this feature's model loading/inference is mocked here via
# `score_pronunciation` itself (unit-tested directly in
# test_pronunciation_service.py) -- these tests only assert pipeline.py's
# own integration contract: the stage runs only when the flag is on AND
# the main submission completed, its own failure never affects the main
# result, and a real cancellation during it still propagates.


def _make_settings(*, pronunciation_enabled: bool) -> MagicMock:
    settings = MagicMock()
    settings.speech_pronunciation_enabled = pronunciation_enabled
    return settings


def _mock_db_with_reference(
    submission: SpeakingSubmission, reference: SpeakingReferenceSentence
) -> MagicMock:
    async def _get(model, _id):
        if model is SpeakingReferenceSentence:
            return reference
        return submission

    db = MagicMock()
    db.get = AsyncMock(side_effect=_get)
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    return db


def _patch_main_pipeline_success(transcript: TranscriptResult, evaluation: SpeakingEvaluation):
    return (
        patch(
            "app.services.speaking.pipeline.storage_service.read_bytes",
            return_value=b"raw-audio",
        ),
        patch(
            "app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav-bytes")
        ),
        patch(
            "app.services.speaking.pipeline.validate_normalized_audio",
            MagicMock(return_value=None),
        ),
        patch("app.services.speaking.pipeline.wav_duration_seconds", return_value=2.0),
        patch("app.services.speaking.pipeline.transcribe", AsyncMock(return_value=transcript)),
        patch(
            "app.services.speaking.pipeline.evaluate_speaking", AsyncMock(return_value=evaluation)
        ),
    )


async def test_pipeline_skips_pronunciation_stage_when_feature_flag_is_off() -> None:
    submission = _make_submission(reference_sentence_id=uuid.uuid4())
    db = _mock_db(submission)
    transcript = TranscriptResult(
        text="hello world today",
        words=[TranscriptWord(word="hello", start=0.0, end=0.4, confidence=0.9)],
    )
    evaluation = _make_evaluation()
    patches = _patch_main_pipeline_success(transcript, evaluation)

    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patch(
        "app.services.speaking.pipeline.get_settings",
        return_value=_make_settings(pronunciation_enabled=False),
    ), patch("app.services.speaking.pipeline.score_pronunciation") as score_mock, patch(
        "app.services.speaking.pipeline.save_pronunciation_result"
    ) as save_mock:
        await process_speaking_submission(db, submission_id=submission.id)

    assert submission.status == SpeakingSubmissionStatus.COMPLETED
    score_mock.assert_not_called()
    save_mock.assert_not_called()


async def test_pipeline_runs_pronunciation_stage_when_flag_on_and_completed() -> None:
    submission = _make_submission(reference_sentence_id=uuid.uuid4())
    reference = SpeakingReferenceSentence(
        id=submission.reference_sentence_id,
        topic_id=uuid.uuid4(),
        external_id="ext-1",
        sentence_text="Hello world today",
        source_file="x.csv",
        source_row_number=1,
    )
    db = _mock_db_with_reference(submission, reference)
    transcript = TranscriptResult(
        text="hello world today",
        words=[TranscriptWord(word="hello", start=0.0, end=0.4, confidence=0.9)],
    )
    evaluation = _make_evaluation()
    patches = _patch_main_pipeline_success(transcript, evaluation)
    pronunciation_result = {"status": "ok", "reference_text": "Hello world today"}

    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patch(
        "app.services.speaking.pipeline.get_settings",
        return_value=_make_settings(pronunciation_enabled=True),
    ), patch(
        "app.services.speaking.pipeline.score_pronunciation",
        MagicMock(return_value=pronunciation_result),
    ) as score_mock, patch(
        "app.services.speaking.pipeline.save_pronunciation_result"
    ) as save_mock:
        await process_speaking_submission(db, submission_id=submission.id)

    assert submission.status == SpeakingSubmissionStatus.COMPLETED
    score_mock.assert_called_once()
    _, kwargs = score_mock.call_args
    assert kwargs["reference_text"] == "Hello world today"
    assert kwargs["wav_bytes"] == b"wav-bytes"
    assert kwargs["audio_passed_silence_check"] is True
    save_mock.assert_called_once_with(submission.id, pronunciation_result)


async def test_pipeline_does_not_run_pronunciation_stage_when_main_flow_failed() -> None:
    """Flag on, but the main Vosk/LLM flow itself failed -- the
    pronunciation stage must never run against an untrusted/partial
    result."""
    submission = _make_submission(reference_sentence_id=uuid.uuid4())
    db = _mock_db_with_real_rollback_semantics(submission)

    with patch(
        "app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw-audio"
    ), patch(
        "app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav-bytes")
    ), patch(
        "app.services.speaking.pipeline.validate_normalized_audio",
        MagicMock(side_effect=SilentAudioError("Audio is empty or silent (rms=0.000000)")),
    ), patch(
        "app.services.speaking.pipeline.get_settings",
        return_value=_make_settings(pronunciation_enabled=True),
    ), patch("app.services.speaking.pipeline.score_pronunciation") as score_mock, patch(
        "app.services.speaking.pipeline.save_pronunciation_result"
    ) as save_mock:
        await process_speaking_submission(db, submission_id=submission.id)

    assert submission.status == SpeakingSubmissionStatus.FAILED
    score_mock.assert_not_called()
    save_mock.assert_not_called()


async def test_pipeline_pronunciation_stage_failure_does_not_affect_completed_submission() -> None:
    """The feature's own failure (an unexpected exception from
    score_pronunciation, or from saving the result) must never turn an
    already-successful submission into FAILED, and the main
    transcript/evaluation must be left exactly as committed."""
    submission = _make_submission(reference_sentence_id=uuid.uuid4())
    reference = SpeakingReferenceSentence(
        id=submission.reference_sentence_id,
        topic_id=uuid.uuid4(),
        external_id="ext-1",
        sentence_text="Hello world today",
        source_file="x.csv",
        source_row_number=1,
    )
    db = _mock_db_with_reference(submission, reference)
    transcript = TranscriptResult(
        text="hello world today",
        words=[TranscriptWord(word="hello", start=0.0, end=0.4, confidence=0.9)],
    )
    evaluation = _make_evaluation(overall_feedback="Nice job.")
    patches = _patch_main_pipeline_success(transcript, evaluation)

    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patch(
        "app.services.speaking.pipeline.get_settings",
        return_value=_make_settings(pronunciation_enabled=True),
    ), patch(
        "app.services.speaking.pipeline.score_pronunciation",
        MagicMock(side_effect=RuntimeError("pronunciation engine blew up")),
    ):
        await process_speaking_submission(db, submission_id=submission.id)  # must not raise

    assert submission.status == SpeakingSubmissionStatus.COMPLETED
    assert submission.processing_error is None
    assert submission.evaluation["overall_feedback"] == "Nice job."
    assert submission.transcript_text == "hello world today"


async def test_pipeline_pronunciation_stage_cancellation_still_propagates() -> None:
    """A real cancellation during the pronunciation stage (e.g. the same
    arq job_timeout that can fire during the main flow) must still
    propagate -- same discipline as the main pipeline's own
    CancelledError handling, never swallowed just because the main result
    already committed successfully."""
    submission = _make_submission(reference_sentence_id=uuid.uuid4())
    reference = SpeakingReferenceSentence(
        id=submission.reference_sentence_id,
        topic_id=uuid.uuid4(),
        external_id="ext-1",
        sentence_text="Hello world today",
        source_file="x.csv",
        source_row_number=1,
    )
    db = _mock_db_with_reference(submission, reference)
    transcript = TranscriptResult(
        text="hello world today",
        words=[TranscriptWord(word="hello", start=0.0, end=0.4, confidence=0.9)],
    )
    evaluation = _make_evaluation()
    patches = _patch_main_pipeline_success(transcript, evaluation)

    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patch(
        "app.services.speaking.pipeline.get_settings",
        return_value=_make_settings(pronunciation_enabled=True),
    ), patch(
        "app.services.speaking.pipeline.score_pronunciation",
        MagicMock(side_effect=asyncio.CancelledError()),
    ):
        with pytest.raises(asyncio.CancelledError):
            await process_speaking_submission(db, submission_id=submission.id)

    # The main result was already committed successfully before the
    # cancellation hit the pronunciation stage.
    assert submission.status == SpeakingSubmissionStatus.COMPLETED


def test_a_duplicate_job_on_the_LEGACY_path_for_a_finished_submission_does_nothing_and_changes_nothing():
    """Final-acceptance audit F-3: the legacy call used to re-process (and overwrite) an already COMPLETED submission."""
    sub = _make_submission(status=SpeakingSubmissionStatus.COMPLETED, transcript_text="kept transcript", evaluation={"overall_score": 77})
    db = _mock_db(sub)
    with patch("app.services.speaking.pipeline.storage_service.read_bytes") as read, \
         patch("app.services.speaking.pipeline.transcribe", AsyncMock()) as asr, \
         patch("app.services.speaking.pipeline.get_ollama_chat_provider") as llm:
        asyncio.run(process_speaking_submission(db, submission_id=sub.id))          # legacy call: no model option, no run kind
    read.assert_not_called()
    asr.assert_not_called()
    llm.assert_not_called()
    assert sub.status == SpeakingSubmissionStatus.COMPLETED and sub.transcript_text == "kept transcript" and sub.evaluation == {"overall_score": 77}
    db.commit.assert_not_called()
