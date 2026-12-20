"""Speaking submission CRUD/permission layer (router-facing) — the actual
transcribe+evaluate pipeline lives in services/speaking/pipeline.py, run by
the worker, not here. This module only validates the upload, persists the
initial PROCESSING row, and enqueues the background job."""

import asyncio
import difflib
import hashlib
import logging
import re
import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, status
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile

from app.core.config import get_settings
from app.models.course import Course
from app.models.enums import SpeakingSubmissionStatus, UserRole
from app.models.lesson import Lesson
from app.models.speaking import SpeakingSubmission
from app.models.speaking_content import SpeakingQuestion, SpeakingReferenceSentence
from app.models.user import User
from app.schemas.speaking import (
    PRONUNCIATION_EXPERIMENTAL_LABEL,
    TEXT_COMPARISON_NOTE,
    PageInfoOut,
    PronunciationResultOut,
    SpeakingEvaluationOut,
    SpeakingSubmissionHistoryItemOut,
    SpeakingSubmissionHistoryPageOut,
    SpeakingSubmissionOut,
    SpeakingSubmissionStatusOut,
    TextComparisonOut,
    TranscriptOut,
    TranscriptWordOut,
)
from app.services.speaking_review import hooks as review_hooks
from app.services.speaking import audio_validation
from app.services.speaking.exact_scoring import scoring_version_of
from app.services.speaking.pronunciation_result_store import load_pronunciation_result
from app.services.storage_service import storage_service
from app.workers.pool import get_arq_pool

logger = logging.getLogger(__name__)
settings = get_settings()

# A double click / network retry re-sends the same bytes within seconds. While the first submission is still PROCESSING the second request returns it instead of creating
# a second row, a second job and a second quota charge. Best effort (Redis); outside this short window an identical re-upload is a legitimate new submission.
DEDUPE_WINDOW_SECONDS = 60

_AUDIO_EXTENSION_ALLOWLIST = {"webm", "wav", "ogg"}


def _dedupe_key(user_id: uuid.UUID, data: bytes) -> str:
    return f"speaking:submit:{user_id}:{hashlib.sha256(data).hexdigest()}"


async def _dedupe_claim(db: AsyncSession, user_id: uuid.UUID, data: bytes) -> tuple[str | None, SpeakingSubmission | None]:
    """Returns (key, existing). `existing` is a still-PROCESSING submission from the same user with the same bytes (return it, create nothing). `key` is held by this request
    until it has created its own row. Any Redis problem means no dedupe (never a failed upload)."""
    key = _dedupe_key(user_id, data)
    try:
        from app.core.rate_limit import get_redis

        r = get_redis()
        if await asyncio.wait_for(r.set(key, "pending", nx=True, ex=DEDUPE_WINDOW_SECONDS), timeout=1.5):
            return key, None
        held = await asyncio.wait_for(r.get(key), timeout=1.5)
        if held and held != "pending":
            try:
                prior = await db.get(SpeakingSubmission, uuid.UUID(str(held)))
            except ValueError:
                prior = None
            if prior is not None and prior.user_id == user_id and prior.status == SpeakingSubmissionStatus.PROCESSING:
                return None, prior
            await asyncio.wait_for(r.set(key, "pending", ex=DEDUPE_WINDOW_SECONDS), timeout=1.5)   # finished or failed meanwhile: a new upload is legitimate
            return key, None
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Bài ghi âm giống hệt đang được gửi. Vui lòng chờ trong giây lát.")
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        logger.warning("submission dedupe unavailable; continuing without it", exc_info=True)
        return None, None


async def _dedupe_release(key: str | None, submission_id: uuid.UUID | None) -> None:
    if key is None:
        return
    try:
        from app.core.rate_limit import get_redis

        r = get_redis()
        if submission_id is None:
            await asyncio.wait_for(r.delete(key), timeout=1.5)
        else:
            await asyncio.wait_for(r.set(key, str(submission_id), ex=DEDUPE_WINDOW_SECONDS), timeout=1.5)
    except Exception:  # noqa: BLE001
        logger.warning("submission dedupe key could not be updated", exc_info=True)


async def _resolve_reference(
    db: AsyncSession, *, sentence_id: uuid.UUID | None, question_id: uuid.UUID | None
) -> tuple[uuid.UUID | None, uuid.UUID | None, uuid.UUID | None]:
    """Validates a client-supplied sentence/question ID actually exists
    before trusting it (never trust an ID from the client without checking)
    and derives `topic_id` from whichever reference was supplied. Returns
    (topic_id, reference_sentence_id, reference_question_id)."""
    if sentence_id is None and question_id is None:
        return None, None, None

    topic_id: uuid.UUID | None = None
    if sentence_id is not None:
        sentence = await db.get(SpeakingReferenceSentence, sentence_id)
        if sentence is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Không tìm thấy câu mẫu tham chiếu.",
            )
        topic_id = sentence.topic_id
    if question_id is not None:
        question = await db.get(SpeakingQuestion, question_id)
        if question is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy câu hỏi tham chiếu."
            )
        topic_id = question.topic_id
    return topic_id, sentence_id, question_id


async def create_submission(
    db: AsyncSession,
    *,
    user: User,
    topic: str,
    lesson_id: uuid.UUID | None,
    file: UploadFile,
    sentence_id: uuid.UUID | None = None,
    question_id: uuid.UUID | None = None,
    model_option_id: str | None = None,
    run_kind: str | None = None,
) -> SpeakingSubmissionStatusOut:
    extension = (file.filename or "").rsplit(".", 1)[-1].lower() if file.filename else ""
    # Round 10: the client MIME and the file name are hints only. The signature, a real decode and the duration
    # decide (413 too large / 415 unsupported or mismatching / 422 empty, corrupt, too short or too long).
    data = await file.read()
    await audio_validation.validate_audio_upload(data, extension=extension, content_type=file.content_type)

    dedupe_key, existing = await _dedupe_claim(db, user.id, data)
    if existing is not None:
        return SpeakingSubmissionStatusOut(submission_id=existing.id, status=existing.status)
    try:
        return await _create_and_enqueue(
            db, user=user, topic=topic, lesson_id=lesson_id, data=data, extension=extension, sentence_id=sentence_id, question_id=question_id,
            model_option_id=model_option_id, run_kind=run_kind, dedupe_key=dedupe_key,
        )
    except BaseException:
        await _dedupe_release(dedupe_key, None)   # nothing was created: the same upload may be retried at once
        raise


async def _create_and_enqueue(
    db: AsyncSession,
    *,
    user: User,
    topic: str,
    lesson_id: uuid.UUID | None,
    data: bytes,
    extension: str,
    sentence_id: uuid.UUID | None,
    question_id: uuid.UUID | None,
    model_option_id: str | None,
    run_kind: str | None,
    dedupe_key: str | None,
) -> SpeakingSubmissionStatusOut:
    # Additive, optional — every pre-existing caller that never sends
    # sentence_id/question_id gets (None, None, None) here, unchanged.
    resolved_topic_id, resolved_sentence_id, resolved_question_id = await _resolve_reference(
        db, sentence_id=sentence_id, question_id=question_id
    )

    now = datetime.now(UTC)
    submission = SpeakingSubmission(
        user_id=user.id,
        lesson_id=lesson_id,
        topic=topic,
        audio_file_path="",
        status=SpeakingSubmissionStatus.PROCESSING,
        submitted_at=now,
        topic_id=resolved_topic_id,
        reference_sentence_id=resolved_sentence_id,
        reference_question_id=resolved_question_id,
    )
    db.add(submission)
    await db.flush()

    relative_path = storage_service.save_bytes(
        f"speaking/{user.id}/{submission.id}", f"original.{extension}", data
    )
    submission.audio_file_path = relative_path
    if user.role == UserRole.STUDENT:
        await review_hooks.enrol_in_transaction(db, submission_id=submission.id, student_id=user.id, model_option_id=model_option_id)
    await db.commit()
    await db.refresh(submission)

    pool = await get_arq_pool()
    if model_option_id is None and run_kind is None:
        # legacy path, byte-for-byte the previous call
        await pool.enqueue_job("evaluate_speaking_submission_task", str(submission.id))
    else:
        # model-selectable path (flag-gated by the callers): the option id is re-validated server-side by the worker
        await pool.enqueue_job("evaluate_speaking_submission_task", str(submission.id), model_option_id, run_kind)

    await _dedupe_release(dedupe_key, submission.id)   # a repeat of the same bytes within the window now resolves to THIS submission while it is processing
    return SpeakingSubmissionStatusOut(submission_id=submission.id, status=submission.status)


async def get_submission_or_404(db: AsyncSession, submission_id: uuid.UUID) -> SpeakingSubmission:
    submission = await db.get(SpeakingSubmission, submission_id)
    if submission is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy bài nộp.")
    return submission


async def _assert_can_view_submission(
    db: AsyncSession, submission: SpeakingSubmission, user: User
) -> None:
    """Owning student, admin (any submission), or the teacher who owns the
    course of `submission.lesson_id` — checkable only because Lesson.course_id
    and Course.teacher_id are both NOT NULL, so the chain is always resolvable
    when lesson_id is set. When lesson_id is NULL (free-topic practice, not
    tied to any course), there is no ownership chain to check at all, so no
    teacher is granted access — deliberately no "any teacher" fallback."""
    if submission.user_id == user.id:
        return
    if user.role == UserRole.ADMIN:
        return
    if user.role == UserRole.TEACHER and submission.lesson_id is not None:
        lesson = await db.get(Lesson, submission.lesson_id)
        course = await db.get(Course, lesson.course_id) if lesson is not None else None
        if course is not None and course.teacher_id == user.id:
            return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN, detail="Bạn không có quyền xem bài nộp này."
    )


_WORD_PATTERN = re.compile(r"[\w']+")


def _tokenize_words(text: str) -> list[str]:
    return [w.lower() for w in _WORD_PATTERN.findall(text)]


def _build_text_comparison(*, transcript_text: str, reference_text: str) -> TextComparisonOut:
    """Word-level diff via difflib — a TEXT similarity measure only. Never
    presented as, or conflated with, pronunciation accuracy (see
    TEXT_COMPARISON_NOTE, carried verbatim in every response)."""
    reference_tokens = _tokenize_words(reference_text)
    transcript_tokens = _tokenize_words(transcript_text)
    matcher = difflib.SequenceMatcher(a=reference_tokens, b=transcript_tokens, autojunk=False)

    words_missing: list[str] = []
    words_different: list[str] = []
    for tag, i1, i2, _j1, _j2 in matcher.get_opcodes():
        if tag == "delete":
            words_missing.extend(reference_tokens[i1:i2])
        elif tag == "replace":
            words_different.extend(reference_tokens[i1:i2])

    return TextComparisonOut(
        transcript=transcript_text,
        referenceText=reference_text,
        textSimilarity=round(matcher.ratio(), 4),
        wordsMissing=words_missing,
        wordsDifferent=words_different,
        note=TEXT_COMPARISON_NOTE,
    )


# LOCAL-SPEAKUP-P0-FIX: a fixed, non-fabricated message for a legacy row
# whose persisted `evaluation` JSONB does not satisfy SpeakingEvaluationOut
# (missing/invalid required fields) — observed in practice on at least one
# historical row. Never invents a score/feedback/transcript in its place;
# only explains, via the same `processingError` field a genuinely FAILED
# submission already uses, that this particular result can't be shown.
_LEGACY_INVALID_EVALUATION_MESSAGE = (
    "Dữ liệu đánh giá của bài nộp này không đầy đủ hoặc không hợp lệ "
    "(có thể là dữ liệu cũ từ một phiên bản trước). Vui lòng ghi âm lại."
)


def _parse_evaluation(raw: dict | None) -> tuple[SpeakingEvaluationOut | None, str | None]:
    """Returns (evaluation, legacy_error_message). Never raises — a
    malformed/incomplete `evaluation` JSONB (e.g. missing rubric_breakdown/
    overall_score/max_score, per the P0 bug this guards against) must
    never turn `GET /speaking/submissions/{id}` into an unhandled 500;
    it degrades to `evaluation=None` plus an explicit, honest message
    instead. The submission's own stored `status` column is left exactly
    as persisted — this function only changes what is SERIALIZED in the
    response, never rewrites history in the database."""
    if not raw:
        return None, None
    try:
        return SpeakingEvaluationOut(**raw), None
    except ValidationError:
        return None, _LEGACY_INVALID_EVALUATION_MESSAGE


async def _to_out(db: AsyncSession, submission: SpeakingSubmission) -> SpeakingSubmissionOut:
    transcript = None
    if submission.transcript_text is not None:
        words = (
            [TranscriptWordOut(**w) for w in submission.transcript_words]
            if submission.transcript_words
            else None
        )
        transcript = TranscriptOut(
            text=submission.transcript_text,
            words=words,
            durationSeconds=submission.duration_seconds or 0.0,
        )
    evaluation, legacy_evaluation_error = _parse_evaluation(submission.evaluation)
    processing_error = submission.processing_error or legacy_evaluation_error

    text_comparison = None
    if submission.reference_sentence_id is not None and submission.transcript_text is not None:
        reference = await db.get(SpeakingReferenceSentence, submission.reference_sentence_id)
        if reference is not None:
            text_comparison = _build_text_comparison(
                transcript_text=submission.transcript_text,
                reference_text=reference.sentence_text,
            )

    return SpeakingSubmissionOut(
        id=submission.id,
        userId=submission.user_id,
        lessonId=submission.lesson_id,
        topic=submission.topic,
        topicId=submission.topic_id,
        referenceSentenceId=submission.reference_sentence_id,
        referenceQuestionId=submission.reference_question_id,
        status=submission.status,
        submittedAt=submission.submitted_at,
        transcript=transcript,
        evaluation=evaluation,
        textComparison=text_comparison,
        processingError=processing_error,
    )


async def get_submission(
    db: AsyncSession, *, submission_id: uuid.UUID, user: User
) -> SpeakingSubmissionOut:
    submission = await get_submission_or_404(db, submission_id)
    await _assert_can_view_submission(db, submission, user)
    return await _to_out(db, submission)


async def list_submissions_for_user(
    db: AsyncSession, *, user: User, page: int, page_size: int
) -> SpeakingSubmissionHistoryPageOut:
    """Own submissions only, regardless of role — no teacher/admin
    broadening here (per the explicit instruction not to invent new access
    rules; the one existing broader rule, `_assert_can_view_submission`,
    applies only to viewing a single submission by ID, not to this list)."""
    page = max(1, page)
    page_size = max(1, min(page_size, 100))

    total_items = (
        await db.scalar(
            select(func.count(SpeakingSubmission.id)).where(
                SpeakingSubmission.user_id == user.id
            )
        )
    ) or 0
    rows = (
        (
            await db.execute(
                select(SpeakingSubmission)
                .where(SpeakingSubmission.user_id == user.id)
                .order_by(SpeakingSubmission.submitted_at.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )
    total_pages = (total_items + page_size - 1) // page_size if total_items else 0
    from app.services.speaking_review.views import student_statuses

    review = await student_statuses(db, [s.id for s in rows])
    items = [
        SpeakingSubmissionHistoryItemOut(
            id=s.id,
            topic=s.topic,
            topicId=s.topic_id,
            referenceSentenceId=s.reference_sentence_id,
            referenceQuestionId=s.reference_question_id,
            status=s.status,
            submittedAt=s.submitted_at,
            # `evaluation` JSONB was written via SpeakingEvaluation.model_dump()
            # (a plain BaseModel, not CamelModel) in speaking_evaluation_service.py
            # -- snake_case keys in the stored JSON, confirmed by reading that
            # module directly, not assumed.
            overallScore=(s.evaluation or {}).get("overall_score") if s.evaluation else None,
            scoringVersion=scoring_version_of(s.evaluation) if s.evaluation else None,
            reviewStatus=review.get(s.id),
        )
        for s in rows
    ]
    return SpeakingSubmissionHistoryPageOut(
        items=items,
        pageInfo=PageInfoOut(
            page=page, pageSize=page_size, totalItems=total_items, totalPages=total_pages
        ),
    )


# --- Pronunciation scoring (LOCAL-PRONUNCIATION-PROTOTYPE) ------------------
# EXPERIMENTAL, feature-flagged — see pipeline.py's own isolated stage and
# pronunciation_result_store.py's JSON-sidecar persistence (no DB column,
# no migration). This endpoint deliberately never 404s for the common
# "nothing to show yet" cases (flag off, not computed, no reference text)
# — those are all `status` values instead, per the frontend's own
# requirement to never error on a missing pronunciation result.


def _invalid_stored_pronunciation_result() -> PronunciationResultOut:
    return PronunciationResultOut(
        status="error",
        reason="stored_result_malformed",
        note=PRONUNCIATION_EXPERIMENTAL_LABEL,
    )


async def get_pronunciation_result(
    db: AsyncSession, *, submission_id: uuid.UUID, user: User
) -> PronunciationResultOut:
    submission = await get_submission_or_404(db, submission_id)
    await _assert_can_view_submission(db, submission, user)

    if not settings.speech_pronunciation_enabled:
        return PronunciationResultOut(status="disabled", note=PRONUNCIATION_EXPERIMENTAL_LABEL)

    raw = load_pronunciation_result(submission.id)
    if raw is None:
        return PronunciationResultOut(
            status="not_available",
            reason="not_computed_for_this_submission",
            note=PRONUNCIATION_EXPERIMENTAL_LABEL,
        )
    try:
        return PronunciationResultOut(**raw)
    except ValidationError:
        return _invalid_stored_pronunciation_result()
