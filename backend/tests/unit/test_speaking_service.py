"""Unit tests for speaking_service (router-facing CRUD/permission layer) —
AsyncSession, storage_service, and the arq pool are always mocked; no real
DB, filesystem, or Redis is used."""

import uuid
from datetime import UTC, datetime
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from tests.unit.audio_fixtures import valid_audio
from tests.unit.fake_redis import FakeRedis
from fastapi import HTTPException, UploadFile
from starlette.datastructures import Headers

from app.models.course import Course
from app.models.enums import CourseLevel, SpeakingSubmissionStatus, UserRole
from app.models.lesson import Lesson
from app.models.speaking import SpeakingSubmission
from app.models.speaking_content import SpeakingQuestion, SpeakingReferenceSentence
from app.models.user import User
from app.services import speaking_service


def _make_user(role: UserRole, **overrides) -> User:
    defaults = dict(
        id=uuid.uuid4(), email="u@example.com", hashed_password="x", full_name="U", role=role
    )
    defaults.update(overrides)
    return User(**defaults)


def _make_course(*, teacher_id: uuid.UUID, **overrides) -> Course:
    defaults = dict(
        id=uuid.uuid4(),
        title="C",
        description="",
        level=CourseLevel.BEGINNER,
        teacher_id=teacher_id,
    )
    defaults.update(overrides)
    return Course(**defaults)


def _make_lesson(*, course_id: uuid.UUID, **overrides) -> Lesson:
    defaults = dict(
        id=uuid.uuid4(),
        course_id=course_id,
        title="L1",
        order_index=0,
        description="",
        duration_minutes=0,
    )
    defaults.update(overrides)
    return Lesson(**defaults)


def _mock_db_for_get(get_by_model: dict[str, object]) -> MagicMock:
    """Dispatches db.get(Model, id) by model name — needed now that
    _assert_can_view_submission may look up Lesson/Course for teacher checks."""
    db = MagicMock()

    async def _get(model, _id):
        return get_by_model.get(model.__name__)

    db.get = AsyncMock(side_effect=_get)
    return db


def _make_submission(*, user_id: uuid.UUID, **overrides) -> SpeakingSubmission:
    defaults = dict(
        id=uuid.uuid4(),
        user_id=user_id,
        lesson_id=None,
        topic="My weekend",
        audio_file_path="speaking/x/y/original.webm",
        status=SpeakingSubmissionStatus.PROCESSING,
        submitted_at=datetime.now(UTC),
        processing_error=None,
        transcript_text=None,
        transcript_words=None,
        duration_seconds=None,
        evaluation=None,
    )
    defaults.update(overrides)
    return SpeakingSubmission(**defaults)


def _fake_upload_file(
    *, filename: str, content: bytes, content_type: str = "audio/webm"
) -> UploadFile:
    return UploadFile(
        file=BytesIO(content), filename=filename, headers=Headers({"content-type": content_type})
    )


def _mock_db(*, get_by_model: dict[str, object] | None = None) -> MagicMock:
    db = MagicMock()
    added: list = []
    get_by_model = get_by_model or {}

    def _add(obj):
        added.append(obj)

    def _backfill() -> None:
        for obj in added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()

    async def _flush() -> None:
        _backfill()

    async def _commit() -> None:
        _backfill()

    async def _refresh(obj) -> None:
        _backfill()

    async def _get(model, _id):
        return get_by_model.get(model.__name__)

    db.add = MagicMock(side_effect=_add)
    db.flush = AsyncMock(side_effect=_flush)
    db.commit = AsyncMock(side_effect=_commit)
    db.refresh = AsyncMock(side_effect=_refresh)
    db.get = AsyncMock(side_effect=_get)
    return db


def _make_reference_sentence(**overrides) -> SpeakingReferenceSentence:
    defaults = dict(
        id=uuid.uuid4(),
        topic_id=uuid.uuid4(),
        external_id="X01:sentences:deadbeef",
        sentence_text="Hello there, how are you today?",
        source_file="x/sentences.csv",
        source_row_number=2,
    )
    defaults.update(overrides)
    return SpeakingReferenceSentence(**defaults)


def _make_question(**overrides) -> SpeakingQuestion:
    defaults = dict(
        id=uuid.uuid4(),
        topic_id=uuid.uuid4(),
        external_id="X01:questions:deadbeef",
        question_text="How are you?",
        source_file="x/questions.csv",
        source_row_number=2,
    )
    defaults.update(overrides)
    return SpeakingQuestion(**defaults)


@pytest.fixture(autouse=True)
def _isolated_redis(monkeypatch):
    """create_submission de-duplicates through Redis; unit tests must never touch the shared Dev Redis."""
    fake = FakeRedis()
    monkeypatch.setattr("app.core.rate_limit.get_redis", lambda: fake)
    return fake


# --- create_submission: upload validation ------------------------------------------------


async def test_create_submission_rejects_unsupported_extension() -> None:
    student = _make_user(UserRole.STUDENT)
    db = _mock_db()
    file = _fake_upload_file(filename="recording.mp3", content=b"data")

    with pytest.raises(HTTPException) as exc_info:
        await speaking_service.create_submission(
            db, user=student, topic="My weekend", lesson_id=None, file=file
        )

    assert exc_info.value.status_code == 415


async def test_create_submission_rejects_empty_file() -> None:
    student = _make_user(UserRole.STUDENT)
    db = _mock_db()
    file = _fake_upload_file(filename="recording.webm", content=b"")

    with pytest.raises(HTTPException) as exc_info:
        await speaking_service.create_submission(
            db, user=student, topic="My weekend", lesson_id=None, file=file
        )

    assert exc_info.value.status_code == 422


async def test_create_submission_rejects_oversized_file() -> None:
    student = _make_user(UserRole.STUDENT)
    db = _mock_db()
    oversized = b"x" * (16 * 1024 * 1024)  # > 15MB default limit
    file = _fake_upload_file(filename="recording.webm", content=oversized)

    with pytest.raises(HTTPException) as exc_info:
        await speaking_service.create_submission(
            db, user=student, topic="My weekend", lesson_id=None, file=file
        )

    assert exc_info.value.status_code == 413


# --- create_submission: happy path, enqueues background job, never a fake result ---------


async def test_create_submission_persists_processing_row_and_enqueues_job() -> None:
    student = _make_user(UserRole.STUDENT)
    db = _mock_db()
    file = _fake_upload_file(filename="recording.webm", content=valid_audio("webm"))
    fake_pool = MagicMock()
    fake_pool.enqueue_job = AsyncMock()

    with patch(
        "app.services.speaking_service.storage_service.save_bytes",
        return_value="speaking/u/s/original.webm",
    ), patch(
        "app.services.speaking_service.get_arq_pool", AsyncMock(return_value=fake_pool)
    ):
        result = await speaking_service.create_submission(
            db, user=student, topic="My weekend", lesson_id=None, file=file
        )

    assert result.status == SpeakingSubmissionStatus.PROCESSING
    db.add.assert_called_once()
    fake_pool.enqueue_job.assert_awaited_once_with(
        "evaluate_speaking_submission_task", str(result.submission_id)
    )


async def test_create_submission_never_returns_a_transcript_or_evaluation() -> None:
    student = _make_user(UserRole.STUDENT)
    db = _mock_db()
    file = _fake_upload_file(filename="recording.wav", content=valid_audio("wav"))
    fake_pool = MagicMock()
    fake_pool.enqueue_job = AsyncMock()

    with patch(
        "app.services.speaking_service.storage_service.save_bytes",
        return_value="speaking/u/s/original.wav",
    ), patch(
        "app.services.speaking_service.get_arq_pool", AsyncMock(return_value=fake_pool)
    ):
        result = await speaking_service.create_submission(
            db, user=student, topic="My weekend", lesson_id=None, file=file
        )

    # SpeakingSubmissionStatusOut has no transcript/evaluation field at all —
    # creation must never wait for or fabricate a result.
    assert not hasattr(result, "transcript")
    assert not hasattr(result, "evaluation")


# --- get_submission: ownership / role-based visibility ------------------------------------


async def test_get_submission_allows_owning_student() -> None:
    student = _make_user(UserRole.STUDENT)
    submission = _make_submission(user_id=student.id)
    db = MagicMock()
    db.get = AsyncMock(return_value=submission)

    result = await speaking_service.get_submission(
        db, submission_id=submission.id, user=student
    )

    assert result.id == submission.id


async def test_get_submission_rejects_other_student() -> None:
    owner = _make_user(UserRole.STUDENT)
    other = _make_user(UserRole.STUDENT, id=uuid.uuid4())
    submission = _make_submission(user_id=owner.id)
    db = MagicMock()
    db.get = AsyncMock(return_value=submission)

    with pytest.raises(HTTPException) as exc_info:
        await speaking_service.get_submission(db, submission_id=submission.id, user=other)

    assert exc_info.value.status_code == 403


async def test_get_submission_allows_teacher_who_owns_the_lesson_course() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    submission = _make_submission(user_id=student.id, lesson_id=lesson.id)
    db = _mock_db_for_get(
        {"SpeakingSubmission": submission, "Lesson": lesson, "Course": course}
    )

    result = await speaking_service.get_submission(db, submission_id=submission.id, user=teacher)

    assert result.id == submission.id


async def test_get_submission_rejects_teacher_who_does_not_own_the_lesson_course() -> None:
    student = _make_user(UserRole.STUDENT)
    owning_teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    other_teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=owning_teacher.id)
    lesson = _make_lesson(course_id=course.id)
    submission = _make_submission(user_id=student.id, lesson_id=lesson.id)
    db = _mock_db_for_get(
        {"SpeakingSubmission": submission, "Lesson": lesson, "Course": course}
    )

    with pytest.raises(HTTPException) as exc_info:
        await speaking_service.get_submission(db, submission_id=submission.id, user=other_teacher)

    assert exc_info.value.status_code == 403


async def test_get_submission_rejects_any_teacher_when_lesson_id_is_null() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    submission = _make_submission(user_id=student.id, lesson_id=None)
    db = _mock_db_for_get({"SpeakingSubmission": submission})

    with pytest.raises(HTTPException) as exc_info:
        await speaking_service.get_submission(db, submission_id=submission.id, user=teacher)

    assert exc_info.value.status_code == 403


async def test_get_submission_allows_admin_when_lesson_id_present() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    admin = _make_user(UserRole.ADMIN, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    submission = _make_submission(user_id=student.id, lesson_id=lesson.id)
    db = _mock_db_for_get(
        {"SpeakingSubmission": submission, "Lesson": lesson, "Course": course}
    )

    result = await speaking_service.get_submission(db, submission_id=submission.id, user=admin)

    assert result.id == submission.id


async def test_get_submission_allows_admin_when_lesson_id_is_null() -> None:
    student = _make_user(UserRole.STUDENT)
    admin = _make_user(UserRole.ADMIN, id=uuid.uuid4())
    submission = _make_submission(user_id=student.id, lesson_id=None)
    db = _mock_db_for_get({"SpeakingSubmission": submission})

    result = await speaking_service.get_submission(db, submission_id=submission.id, user=admin)

    assert result.id == submission.id


async def test_get_submission_raises_404_when_missing() -> None:
    db = MagicMock()
    db.get = AsyncMock(return_value=None)

    with pytest.raises(HTTPException) as exc_info:
        await speaking_service.get_submission(
            db, submission_id=uuid.uuid4(), user=_make_user(UserRole.STUDENT)
        )

    assert exc_info.value.status_code == 404


# --- get_submission: response shape reflects status honestly ------------------------------


async def test_get_submission_reports_failed_status_with_error_and_no_evaluation() -> None:
    student = _make_user(UserRole.STUDENT)
    submission = _make_submission(
        user_id=student.id,
        status=SpeakingSubmissionStatus.FAILED,
        processing_error="Audio normalization failed: bad codec",
    )
    db = MagicMock()
    db.get = AsyncMock(return_value=submission)

    result = await speaking_service.get_submission(db, submission_id=submission.id, user=student)

    assert result.status == SpeakingSubmissionStatus.FAILED
    assert result.processing_error == "Audio normalization failed: bad codec"
    assert result.evaluation is None
    assert result.transcript is None


# --- create_submission: reference-bound (sentence_id/question_id) -----------------------


async def test_create_submission_without_reference_ids_keeps_old_free_topic_behavior() -> None:
    """The exact pre-existing call shape (no sentence_id/question_id at all)
    must still work byte-for-byte -- never require a topic/reference for
    free-topic practice."""
    student = _make_user(UserRole.STUDENT)
    db = _mock_db()
    file = _fake_upload_file(filename="recording.webm", content=valid_audio("webm"))
    fake_pool = MagicMock()
    fake_pool.enqueue_job = AsyncMock()

    with patch(
        "app.services.speaking_service.storage_service.save_bytes",
        return_value="speaking/u/s/original.webm",
    ), patch("app.services.speaking_service.get_arq_pool", AsyncMock(return_value=fake_pool)):
        result = await speaking_service.create_submission(
            db, user=student, topic="My weekend", lesson_id=None, file=file
        )

    assert result.status == SpeakingSubmissionStatus.PROCESSING
    created = db.add.call_args_list[0].args[0]
    assert created.topic_id is None
    assert created.reference_sentence_id is None
    assert created.reference_question_id is None


async def test_create_submission_with_valid_sentence_id_sets_topic_id_from_sentence() -> None:
    student = _make_user(UserRole.STUDENT)
    sentence = _make_reference_sentence()
    db = _mock_db(get_by_model={"SpeakingReferenceSentence": sentence})
    file = _fake_upload_file(filename="recording.webm", content=valid_audio("webm"))
    fake_pool = MagicMock()
    fake_pool.enqueue_job = AsyncMock()

    with patch(
        "app.services.speaking_service.storage_service.save_bytes",
        return_value="speaking/u/s/original.webm",
    ), patch("app.services.speaking_service.get_arq_pool", AsyncMock(return_value=fake_pool)):
        await speaking_service.create_submission(
            db,
            user=student,
            topic="Practice",
            lesson_id=None,
            file=file,
            sentence_id=sentence.id,
        )

    created = db.add.call_args_list[0].args[0]
    assert created.reference_sentence_id == sentence.id
    assert created.topic_id == sentence.topic_id
    assert created.reference_question_id is None


async def test_create_submission_with_unknown_sentence_id_raises_404_not_trusted_blindly() -> None:
    """Never trust an ID from the client without checking it exists."""
    student = _make_user(UserRole.STUDENT)
    db = _mock_db(get_by_model={"SpeakingReferenceSentence": None})
    file = _fake_upload_file(filename="recording.webm", content=valid_audio("webm"))

    with pytest.raises(HTTPException) as exc_info:
        await speaking_service.create_submission(
            db,
            user=student,
            topic="Practice",
            lesson_id=None,
            file=file,
            sentence_id=uuid.uuid4(),
        )

    assert exc_info.value.status_code == 404
    db.add.assert_not_called()


async def test_create_submission_with_valid_question_id_sets_topic_id_from_question() -> None:
    student = _make_user(UserRole.STUDENT)
    question = _make_question()
    db = _mock_db(get_by_model={"SpeakingQuestion": question})
    file = _fake_upload_file(filename="recording.webm", content=valid_audio("webm"))
    fake_pool = MagicMock()
    fake_pool.enqueue_job = AsyncMock()

    with patch(
        "app.services.speaking_service.storage_service.save_bytes",
        return_value="speaking/u/s/original.webm",
    ), patch("app.services.speaking_service.get_arq_pool", AsyncMock(return_value=fake_pool)):
        await speaking_service.create_submission(
            db,
            user=student,
            topic="Practice",
            lesson_id=None,
            file=file,
            question_id=question.id,
        )

    created = db.add.call_args_list[0].args[0]
    assert created.reference_question_id == question.id
    assert created.topic_id == question.topic_id


# --- get_submission: text comparison (transcript vs. reference sentence) -----------------


async def test_get_submission_includes_text_comparison_when_reference_sentence_set() -> None:
    student = _make_user(UserRole.STUDENT)
    sentence = _make_reference_sentence(sentence_text="Hello there how are you")
    submission = _make_submission(
        user_id=student.id,
        status=SpeakingSubmissionStatus.COMPLETED,
        reference_sentence_id=sentence.id,
        transcript_text="hello there how is you",  # "is" instead of "are" -- a diff
    )
    db = _mock_db_for_get(
        {"SpeakingSubmission": submission, "SpeakingReferenceSentence": sentence}
    )

    result = await speaking_service.get_submission(db, submission_id=submission.id, user=student)

    assert result.text_comparison is not None
    assert result.text_comparison.transcript == "hello there how is you"
    assert result.text_comparison.reference_text == "Hello there how are you"
    assert 0.0 <= result.text_comparison.text_similarity <= 1.0
    assert "are" in result.text_comparison.words_different
    # Explicit, fixed caveat — never a pronunciation-accuracy claim.
    assert result.text_comparison.note == speaking_service.TEXT_COMPARISON_NOTE
    assert "phát âm" in speaking_service.TEXT_COMPARISON_NOTE  # mentions it ONLY to disclaim it
    assert "KHÔNG" in speaking_service.TEXT_COMPARISON_NOTE


async def test_get_submission_text_comparison_none_when_no_reference_sentence() -> None:
    student = _make_user(UserRole.STUDENT)
    submission = _make_submission(
        user_id=student.id,
        status=SpeakingSubmissionStatus.COMPLETED,
        transcript_text="hello world",
    )
    db = MagicMock()
    db.get = AsyncMock(return_value=submission)

    result = await speaking_service.get_submission(db, submission_id=submission.id, user=student)

    assert result.text_comparison is None


async def test_get_submission_text_comparison_none_while_still_processing() -> None:
    """A reference was selected, but transcript isn't ready yet -- never
    compute a comparison against an absent transcript."""
    student = _make_user(UserRole.STUDENT)
    sentence = _make_reference_sentence()
    submission = _make_submission(
        user_id=student.id,
        status=SpeakingSubmissionStatus.PROCESSING,
        reference_sentence_id=sentence.id,
        transcript_text=None,
    )
    db = _mock_db_for_get(
        {"SpeakingSubmission": submission, "SpeakingReferenceSentence": sentence}
    )

    result = await speaking_service.get_submission(db, submission_id=submission.id, user=student)

    assert result.text_comparison is None


def test_build_text_comparison_detects_missing_and_different_words() -> None:
    comparison = speaking_service._build_text_comparison(
        transcript_text="I like apples",
        reference_text="I really like apples and oranges",
    )
    # "really" (mid-sentence) and "and oranges" (trailing) are both in the
    # reference but absent from the transcript -- all 3 reported as missing.
    assert comparison.words_missing == ["really", "and", "oranges"]
    assert comparison.words_different == []
    assert comparison.text_similarity < 1.0
    assert comparison.note == speaking_service.TEXT_COMPARISON_NOTE


def test_build_text_comparison_identical_text_has_similarity_one() -> None:
    comparison = speaking_service._build_text_comparison(
        transcript_text="Hello world", reference_text="hello world"
    )
    assert comparison.text_similarity == 1.0
    assert comparison.words_missing == []
    assert comparison.words_different == []


# --- list_submissions_for_user: history, own-only, pagination -----------------------------


def _mock_db_for_list(*, total: int, rows: list) -> MagicMock:
    db = MagicMock()
    db.scalar = AsyncMock(return_value=total)

    scalars_result = MagicMock()
    scalars_result.all = MagicMock(return_value=rows)
    execute_result = MagicMock()
    execute_result.scalars = MagicMock(return_value=scalars_result)
    db.execute = AsyncMock(return_value=execute_result)
    return db


async def test_list_submissions_for_user_maps_rows_and_page_info() -> None:
    student = _make_user(UserRole.STUDENT)
    s1 = _make_submission(
        user_id=student.id,
        evaluation={
            "overall_score": 85,
            "max_score": 100,
            "rubric_breakdown": [],
            "overall_feedback": "",
            "grammar_notes": [],
            "vocabulary_notes": [],
            "fluency_notes": [],
            "corrected_version": "",
            "strengths": [],
            "suggestions": [],
        },
    )
    s2 = _make_submission(user_id=student.id)
    db = _mock_db_for_list(total=2, rows=[s1, s2])

    result = await speaking_service.list_submissions_for_user(
        db, user=student, page=1, page_size=20
    )

    assert result.page_info.total_items == 2
    assert result.page_info.page == 1
    assert len(result.items) == 2
    assert result.items[0].overall_score == 85
    assert result.items[1].overall_score is None


async def test_list_submissions_for_user_clamps_page_size() -> None:
    student = _make_user(UserRole.STUDENT)
    db = _mock_db_for_list(total=0, rows=[])

    result = await speaking_service.list_submissions_for_user(
        db, user=student, page=0, page_size=9999
    )

    assert result.page_info.page == 1  # clamped up from 0
    assert result.page_info.page_size == 100  # clamped down from 9999


async def test_get_submission_handles_legacy_incomplete_evaluation_without_500() -> None:
    """LOCAL-SPEAKUP-P0-FIX: a historical row whose persisted `evaluation`
    JSONB is missing required fields (the exact shape observed in the
    real P0 bug -- a dict with none of rubric_breakdown/overall_score/
    max_score) must never raise out of get_submission(). It degrades to
    evaluation=None plus an explicit, non-fabricated error message in
    processing_error -- the stored `status` column itself is read back
    exactly as persisted, never silently rewritten."""
    student = _make_user(UserRole.STUDENT)
    submission = _make_submission(
        user_id=student.id,
        status=SpeakingSubmissionStatus.COMPLETED,
        transcript_text="hello world today",
        processing_error=None,
        evaluation={
            "strengths": [],
            "suggestions": [],
            "fluency_notes": [],
            "grammar_notes": [],
            "overall_feedback": "Hệ thống chưa ghi nhận được câu trả lời từ bạn.",
            "vocabulary_notes": [],
            "corrected_version": "",
            # Missing: rubric_breakdown, overall_score, max_score.
        },
    )
    db = MagicMock()
    db.get = AsyncMock(return_value=submission)

    result = await speaking_service.get_submission(db, submission_id=submission.id, user=student)

    assert result.status == SpeakingSubmissionStatus.COMPLETED  # stored value, not rewritten
    assert result.evaluation is None  # never fabricated
    assert result.processing_error == speaking_service._LEGACY_INVALID_EVALUATION_MESSAGE
    # The (valid) transcript is still shown even though evaluation is unusable.
    assert result.transcript is not None
    assert result.transcript.text == "hello world today"


async def test_get_submission_still_works_for_a_genuinely_failed_submission() -> None:
    """A real FAILED submission's own processing_error must still come
    through unchanged -- the legacy-evaluation fallback message must
    never override a real, already-present error."""
    student = _make_user(UserRole.STUDENT)
    submission = _make_submission(
        user_id=student.id,
        status=SpeakingSubmissionStatus.FAILED,
        processing_error="Speech-to-text failed: model error",
        evaluation=None,
    )
    db = MagicMock()
    db.get = AsyncMock(return_value=submission)

    result = await speaking_service.get_submission(db, submission_id=submission.id, user=student)

    assert result.status == SpeakingSubmissionStatus.FAILED
    assert result.processing_error == "Speech-to-text failed: model error"
    assert result.evaluation is None


async def test_get_submission_includes_transcript_and_evaluation_when_completed() -> None:
    student = _make_user(UserRole.STUDENT)
    submission = _make_submission(
        user_id=student.id,
        status=SpeakingSubmissionStatus.COMPLETED,
        transcript_text="hello world",
        transcript_words=[{"word": "hello", "start": 0.0, "end": 0.4, "confidence": 0.9}],
        duration_seconds=1.2,
        evaluation={
            "overall_score": 85,
            "max_score": 100,
            "rubric_breakdown": [
                {"category": "content", "score": 35, "max_score": 40, "feedback": "x"},
                {"category": "grammar", "score": 20, "max_score": 25, "feedback": "x"},
                {"category": "vocabulary", "score": 18, "max_score": 20, "feedback": "x"},
                {"category": "fluency", "score": 12, "max_score": 15, "feedback": "x"},
            ],
            "overall_feedback": "Nice job.",
            "grammar_notes": [],
            "vocabulary_notes": [],
            "fluency_notes": [],
            "corrected_version": "Hello world.",
            "strengths": [],
            "suggestions": [],
        },
    )
    db = MagicMock()
    db.get = AsyncMock(return_value=submission)

    result = await speaking_service.get_submission(db, submission_id=submission.id, user=student)

    assert result.status == SpeakingSubmissionStatus.COMPLETED
    assert result.transcript.text == "hello world"
    assert result.transcript.words[0].word == "hello"
    assert result.evaluation.overall_feedback == "Nice job."
    assert result.evaluation.overall_score == 85
    assert result.evaluation.max_score == 100
    assert len(result.evaluation.rubric_breakdown) == 4


# --- Pronunciation scoring (LOCAL-PRONUNCIATION-PROTOTYPE) ------------------
# EXPERIMENTAL, feature-flagged — ownership checks reuse
# _assert_can_view_submission exactly as get_submission does (not
# re-tested exhaustively here, see the ownership tests above), so these
# tests focus on the feature's own status-branching contract.


async def test_get_pronunciation_result_returns_disabled_when_flag_off() -> None:
    student = _make_user(UserRole.STUDENT)
    submission = _make_submission(user_id=student.id)
    db = MagicMock()
    db.get = AsyncMock(return_value=submission)

    with patch.object(speaking_service.settings, "speech_pronunciation_enabled", False):
        result = await speaking_service.get_pronunciation_result(
            db, submission_id=submission.id, user=student
        )

    assert result.status == "disabled"


async def test_get_pronunciation_result_returns_not_available_when_never_computed() -> None:
    student = _make_user(UserRole.STUDENT)
    submission = _make_submission(user_id=student.id)
    db = MagicMock()
    db.get = AsyncMock(return_value=submission)

    with patch.object(speaking_service.settings, "speech_pronunciation_enabled", True), patch(
        "app.services.speaking_service.load_pronunciation_result", return_value=None
    ):
        result = await speaking_service.get_pronunciation_result(
            db, submission_id=submission.id, user=student
        )

    assert result.status == "not_available"


async def test_get_pronunciation_result_returns_stored_ok_result() -> None:
    student = _make_user(UserRole.STUDENT)
    submission = _make_submission(user_id=student.id)
    db = MagicMock()
    db.get = AsyncMock(return_value=submission)
    stored = {
        "status": "ok",
        "reference_text": "Hello world",
        "alignment": {
            "words": [
                {"word": "HELLO", "start_frame": 0, "end_frame": 5, "align_score": 9.0}
            ],
            "mean_align_score": 9.0,
            "emission_frames": 50,
        },
        "phoneme": {"decoded_phonemes": "h ə l oʊ", "raw_logit_frames": 50},
        "prosody": {"mean_pitch_hz": 180.0, "voiced_frame_ratio": 0.9, "rms_energy": 0.05},
        "note": "Experimental — chưa được kiểm định bằng người chấm",
    }

    with patch.object(speaking_service.settings, "speech_pronunciation_enabled", True), patch(
        "app.services.speaking_service.load_pronunciation_result", return_value=stored
    ):
        result = await speaking_service.get_pronunciation_result(
            db, submission_id=submission.id, user=student
        )

    assert result.status == "ok"
    assert result.reference_text == "Hello world"
    assert result.alignment.mean_align_score == 9.0
    assert result.alignment.words[0].word == "HELLO"
    assert result.phoneme.decoded_phonemes == "h ə l oʊ"
    assert result.prosody.mean_pitch_hz == 180.0


async def test_get_pronunciation_result_degrades_safely_on_malformed_stored_json() -> None:
    """A stored result that doesn't satisfy PronunciationResultOut's own
    schema (e.g. hand-corrupted file, or a future format change) must
    never turn this endpoint into an unhandled 500 — same discipline as
    _parse_evaluation's handling of a legacy-invalid `evaluation` JSONB."""
    student = _make_user(UserRole.STUDENT)
    submission = _make_submission(user_id=student.id)
    db = MagicMock()
    db.get = AsyncMock(return_value=submission)

    with patch.object(speaking_service.settings, "speech_pronunciation_enabled", True), patch(
        "app.services.speaking_service.load_pronunciation_result",
        return_value={"not_a_valid_shape": True},
    ):
        result = await speaking_service.get_pronunciation_result(
            db, submission_id=submission.id, user=student
        )

    assert result.status == "error"


async def test_get_pronunciation_result_rejects_other_student() -> None:
    owner = _make_user(UserRole.STUDENT)
    other = _make_user(UserRole.STUDENT, id=uuid.uuid4())
    submission = _make_submission(user_id=owner.id)
    db = MagicMock()
    db.get = AsyncMock(return_value=submission)

    with pytest.raises(HTTPException) as exc_info:
        await speaking_service.get_pronunciation_result(
            db, submission_id=submission.id, user=other
        )

    assert exc_info.value.status_code == 403
