"""AI Center (admin) service — AI_CENTER_IMPLEMENTATION_PLAN.md §1-2.
Deliberately read-mostly, reusing the EXISTING ingestion/retrieval
pipeline and entity-level status columns (no new job table, no second
ingestion pipeline, no change to the shared ChatProvider interface, no
paid-provider fallback -- see that plan's §5 "what is not done")."""

import re
import uuid
from datetime import UTC, date, datetime, timedelta
from math import ceil

import httpx
from fastapi import HTTPException, status
from pydantic import BaseModel
from redis.exceptions import RedisError
from sqlalchemy import Date, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.rate_limit import check_and_increment_ai_quota, get_redis
from app.models.course import Course
from app.models.chat import ChatMessage
from app.models.enums import ChatRole, SlideDeckStatus, SpeakingSubmissionStatus
from app.models.lesson import ChunkEmbedding, Lesson, SlideChunk, SlideDeck, SlidePage
from app.models.assignment import GradingResult
from app.models.speaking import SpeakingSessionTurn, SpeakingSubmission
from app.schemas.admin_ai import (
    AiActivityPointOut,
    AiAnalyticsOut,
    AiCountOut,
    AiEmbeddingGroupOut,
    AiWorkerStatusOut,
    AiDocumentDetailOut,
    AiDocumentListOut,
    AiDocumentOut,
    AiDocumentPagePreviewOut,
    AiEmbeddingIdentityOut,
    AiJobListOut,
    AiJobOut,
    AiOllamaStatusOut,
    AiOverviewOut,
    AiRedisStatusOut,
    RagEvalResultOut,
    RagEvalRetrievedChunkOut,
)
from app.schemas.speaking_content import PageInfoOut
from app.services.ai.chat_provider import ChatProvider
from app.services.ai.embedding_config import get_ollama_retrieval_identity
from app.services.ai.embedding_readiness import check_lesson_embedding_readiness
from app.services.ai.ollama_embedding_provider import OllamaEmbeddingError
from app.services.ai.rag_service import retrieve_relevant_chunks_by_identity
from app.services.ai.redis_concurrency_limiter import RedisConcurrencyLimiter
from app.workers.pool import get_arq_pool

OLLAMA_HEALTH_TIMEOUT_SECONDS = 5.0
DOCUMENT_PAGE_PREVIEW_CHAR_LIMIT = 500
RECENT_JOBS_LIMIT = 50


# --- Overview ----------------------------------------------------------------------


async def _check_ollama() -> AiOllamaStatusOut:
    settings = get_settings()
    base_url = settings.ollama_chat_base_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=OLLAMA_HEALTH_TIMEOUT_SECONDS) as client:
            response = await client.get(f"{base_url}/api/tags")
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPError as exc:
        return AiOllamaStatusOut(
            reachable=False,
            error=str(exc),
            pulledModels=[],
            chatModelConfigured=settings.ollama_chat_model,
            # Unknown, NOT False: with no /api/tags response we cannot say
            # whether the model is pulled. The real connection error stays in `error`.
            chatModelPulled=None,
            embeddingModelConfigured="mxbai-embed-large",
            embeddingModelPulled=None,
        )

    pulled_names = [m.get("name", "") for m in data.get("models", []) if isinstance(m, dict)]

    def _is_pulled(configured: str) -> bool:
        return any(name == configured or name.startswith(f"{configured}:") for name in pulled_names)

    embedding_model_configured = "mxbai-embed-large"
    return AiOllamaStatusOut(
        reachable=True,
        error=None,
        pulledModels=pulled_names,
        chatModelConfigured=settings.ollama_chat_model,
        chatModelPulled=_is_pulled(settings.ollama_chat_model),
        embeddingModelConfigured=embedding_model_configured,
        embeddingModelPulled=_is_pulled(embedding_model_configured),
    )


async def _check_redis() -> AiRedisStatusOut:
    settings = get_settings()
    try:
        redis = get_redis()
        await redis.ping()
    except RedisError as exc:
        return AiRedisStatusOut(reachable=False, error=str(exc))

    limiter = RedisConcurrencyLimiter(
        redis=redis,
        name=settings.ollama_redis_semaphore_name,
        max_concurrent=settings.ollama_chat_max_concurrent,
        max_queued=settings.ollama_chat_max_queued,
        max_queue_wait_seconds=settings.ollama_chat_queue_wait_seconds,
        lease_seconds=settings.ollama_semaphore_lease_seconds,
        renew_interval_seconds=settings.ollama_semaphore_renew_interval_seconds,
        poll_interval_seconds=settings.ollama_semaphore_poll_interval_seconds,
    )
    in_flight = await limiter.get_in_flight_count()
    waiting = await limiter.get_waiting_count()
    return AiRedisStatusOut(reachable=True, inFlightRequests=in_flight, waitingRequests=waiting)


_ARQ_HEALTH_KEY = "arq:queue:health-check"
_ARQ_QUEUE_KEY = "arq:queue"


def _health_int(raw: str, name: str) -> int | None:
    match = re.search(rf"(?:^|\s){name}=(\d+)", raw)
    return int(match.group(1)) if match else None


async def _check_worker() -> AiWorkerStatusOut:
    """Worker liveness from ARQ's own heartbeat key; unknown if Redis is down."""
    try:
        redis = get_redis()
        raw = await redis.get(_ARQ_HEALTH_KEY)
        queued = await redis.zcard(_ARQ_QUEUE_KEY)
    except RedisError as exc:
        return AiWorkerStatusOut(alive=None, error=str(exc))
    if raw is None:
        return AiWorkerStatusOut(alive=False, queuedJobs=queued)
    return AiWorkerStatusOut(
        alive=True,
        rawHealth=raw,
        jobsCompleted=_health_int(raw, "j_complete"),
        jobsFailed=_health_int(raw, "j_failed"),
        jobsRetried=_health_int(raw, "j_retried"),
        jobsOngoing=_health_int(raw, "j_ongoing"),
        queuedJobs=queued,
    )


async def get_overview(db: AsyncSession) -> AiOverviewOut:
    async def count(query) -> int:
        return (await db.scalar(query)) or 0

    documents_total = await count(select(func.count()).select_from(SlideDeck))
    documents_ready = await count(
        select(func.count())
        .select_from(SlideDeck)
        .where(SlideDeck.status == SlideDeckStatus.READY)
    )
    documents_processing = await count(
        select(func.count())
        .select_from(SlideDeck)
        .where(SlideDeck.status == SlideDeckStatus.PROCESSING)
    )
    documents_failed = await count(
        select(func.count())
        .select_from(SlideDeck)
        .where(SlideDeck.status == SlideDeckStatus.FAILED)
    )
    total_chunks = await count(select(func.count()).select_from(SlideChunk))
    total_embeddings = await count(select(func.count()).select_from(ChunkEmbedding))
    total_speaking_submissions = await count(
        select(func.count()).select_from(SpeakingSubmission)
    )
    total_speaking_session_turns = await count(
        select(func.count()).select_from(SpeakingSessionTurn)
    )

    identity = get_ollama_retrieval_identity()

    return AiOverviewOut(
        ollama=await _check_ollama(),
        redis=await _check_redis(),
        worker=await _check_worker(),
        embeddingIdentity=AiEmbeddingIdentityOut(
            providerName=identity.provider_name,
            model=identity.model,
            embeddingVersion=identity.embedding_version,
            dimension=identity.dimension,
        ),
        documentsTotal=documents_total,
        documentsReady=documents_ready,
        documentsProcessing=documents_processing,
        documentsFailed=documents_failed,
        totalChunks=total_chunks,
        totalEmbeddings=total_embeddings,
        totalSpeakingSubmissions=total_speaking_submissions,
        totalSpeakingSessionTurns=total_speaking_session_turns,
        gpuRamMonitoringSupported=False,
    )


# --- Data Management (documents = SlideDeck, reusing the existing per- ------------
# lesson ingestion pipeline -- AI_CENTER_IMPLEMENTATION_PLAN.md §4.2 decision (a):
# no standalone "document not tied to a lesson" upload in the MVP) ----------------


def _document_out(
    deck: SlideDeck, *, lesson_title: str, course_title: str, chunk_count: int
) -> AiDocumentOut:
    return AiDocumentOut(
        id=deck.id,
        lessonId=deck.lesson_id,
        lessonTitle=lesson_title,
        courseTitle=course_title,
        fileType=deck.file_type,
        status=deck.status,
        processingError=deck.processing_error,
        chunkCount=chunk_count,
        createdAt=deck.created_at,
        updatedAt=deck.updated_at,
    )


async def list_documents(db: AsyncSession, *, page: int, page_size: int) -> AiDocumentListOut:
    total_items = await db.scalar(select(func.count()).select_from(SlideDeck)) or 0

    rows = (
        (
            await db.execute(
                select(SlideDeck, Lesson.title, Course.title)
                .join(Lesson, SlideDeck.lesson_id == Lesson.id)
                .join(Course, Lesson.course_id == Course.id)
                .order_by(SlideDeck.created_at.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .all()
    )

    items: list[AiDocumentOut] = []
    for deck, lesson_title, course_title in rows:
        chunk_count = await db.scalar(
            select(func.count())
            .select_from(SlideChunk)
            .where(SlideChunk.lesson_id == deck.lesson_id)
        )
        items.append(
            _document_out(
                deck,
                lesson_title=lesson_title,
                course_title=course_title,
                chunk_count=chunk_count or 0,
            )
        )

    return AiDocumentListOut(
        items=items,
        pageInfo=PageInfoOut(
            page=page,
            pageSize=page_size,
            totalItems=total_items,
            totalPages=max(1, ceil(total_items / page_size)),
        ),
    )


async def get_document_detail(db: AsyncSession, *, deck_id: uuid.UUID) -> AiDocumentDetailOut:
    row = (
        await db.execute(
            select(SlideDeck, Lesson.title, Course.title)
            .join(Lesson, SlideDeck.lesson_id == Lesson.id)
            .join(Course, Lesson.course_id == Course.id)
            .where(SlideDeck.id == deck_id)
        )
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy tài liệu này."
        )
    deck, lesson_title, course_title = row

    chunk_count = await db.scalar(
        select(func.count()).select_from(SlideChunk).where(SlideChunk.lesson_id == deck.lesson_id)
    ) or 0

    page_rows = (
        await db.execute(
            select(SlidePage)
            .where(SlidePage.slide_deck_id == deck.id)
            .order_by(SlidePage.page_number)
        )
    ).scalars().all()
    pages = [
        AiDocumentPagePreviewOut(
            pageNumber=p.page_number,
            title=p.title,
            extractedTextPreview=(
                p.extracted_text[:DOCUMENT_PAGE_PREVIEW_CHAR_LIMIT]
                + ("…" if len(p.extracted_text) > DOCUMENT_PAGE_PREVIEW_CHAR_LIMIT else "")
            ),
        )
        for p in page_rows
    ]

    identity = get_ollama_retrieval_identity()
    readiness = await check_lesson_embedding_readiness(
        db, lesson_id=deck.lesson_id, identity=identity
    )

    return AiDocumentDetailOut(
        document=_document_out(
            deck, lesson_title=lesson_title, course_title=course_title, chunk_count=chunk_count
        ),
        pages=pages,
        embeddingStatus=readiness.status.value,
        embeddingTotalChunks=readiness.total_chunks,
        embeddingReadyChunks=readiness.ready_chunks,
    )


async def retry_document(db: AsyncSession, *, deck_id: uuid.UUID) -> AiDocumentOut:
    """Re-enqueues the EXISTING `process_slide_deck_task` job -- never a
    second ingestion pipeline. Only valid for a FAILED deck: retrying a
    deck that's already `ready` or still `processing` would race the
    worker and/or silently discard a result that's already correct."""
    row = (
        await db.execute(
            select(SlideDeck, Lesson.title, Course.title)
            .join(Lesson, SlideDeck.lesson_id == Lesson.id)
            .join(Course, Lesson.course_id == Course.id)
            .where(SlideDeck.id == deck_id)
        )
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy tài liệu này."
        )
    deck, lesson_title, course_title = row

    if deck.status != SlideDeckStatus.FAILED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Chỉ có thể xử lý lại tài liệu đang ở trạng thái lỗi (failed).",
        )

    deck.status = SlideDeckStatus.PROCESSING
    deck.processing_error = None
    await db.commit()
    await db.refresh(deck)

    pool = await get_arq_pool()
    await pool.enqueue_job("process_slide_deck_task", str(deck.id))

    chunk_count = (
        await db.scalar(
            select(func.count())
            .select_from(SlideChunk)
            .where(SlideChunk.lesson_id == deck.lesson_id)
        )
        or 0
    )
    return _document_out(
        deck, lesson_title=lesson_title, course_title=course_title, chunk_count=chunk_count
    )


# --- Processing Jobs — status already lives on each entity (no new table) --------


async def list_recent_jobs(db: AsyncSession) -> AiJobListOut:
    jobs: list[AiJobOut] = []

    deck_rows = (
        await db.execute(
            select(SlideDeck, Lesson.title)
            .join(Lesson, SlideDeck.lesson_id == Lesson.id)
            .where(SlideDeck.status.in_([SlideDeckStatus.PROCESSING, SlideDeckStatus.FAILED]))
            .order_by(SlideDeck.updated_at.desc())
            .limit(RECENT_JOBS_LIMIT)
        )
    ).all()
    for deck, lesson_title in deck_rows:
        jobs.append(
            AiJobOut(
                id=deck.id,
                kind="document_ingestion",
                label=f"Nạp tài liệu — {lesson_title}",
                status=deck.status.value,
                processingError=deck.processing_error,
                createdAt=deck.created_at,
            )
        )

    submission_rows = (
        await db.execute(
            select(SpeakingSubmission)
            .where(
                SpeakingSubmission.status.in_(
                    [SpeakingSubmissionStatus.PROCESSING, SpeakingSubmissionStatus.FAILED]
                )
            )
            .order_by(SpeakingSubmission.submitted_at.desc())
            .limit(RECENT_JOBS_LIMIT)
        )
    ).scalars().all()
    for sub in submission_rows:
        jobs.append(
            AiJobOut(
                id=sub.id,
                kind="speaking_submission",
                label=f"Bài nộp Speaking — {sub.topic}",
                status=sub.status.value,
                processingError=sub.processing_error,
                createdAt=sub.submitted_at,
            )
        )

    turn_rows = (
        await db.execute(
            select(SpeakingSessionTurn)
            .where(
                SpeakingSessionTurn.status.in_(
                    [SpeakingSubmissionStatus.PROCESSING, SpeakingSubmissionStatus.FAILED]
                )
            )
            .order_by(SpeakingSessionTurn.created_at.desc())
            .limit(RECENT_JOBS_LIMIT)
        )
    ).scalars().all()
    for turn in turn_rows:
        jobs.append(
            AiJobOut(
                id=turn.id,
                kind="speaking_session_turn",
                label=f"Lượt hội thoại AI Speaking Partner #{turn.turn_index}",
                status=turn.status.value,
                processingError=turn.processing_error,
                createdAt=turn.created_at,
            )
        )

    jobs.sort(key=lambda j: j.created_at, reverse=True)
    return AiJobListOut(items=jobs[:RECENT_JOBS_LIMIT])


# --- RAG Evaluation — ad-hoc only in the MVP, no saved query sets/history ---------
# (AI_CENTER_IMPLEMENTATION_PLAN.md §2.2: deferred, not blocking) -----------------


class _RagEvalAnswerOutput(BaseModel):
    answer: str


_RAG_EVAL_ANSWER_SYSTEM_PROMPT = """Bạn là một trợ lý trả lời câu hỏi dựa HOÀN TOÀN vào các đoạn \
trích dưới đây (được truy xuất từ kho tri thức). Nếu các đoạn trích không chứa đủ thông tin để trả \
lời, hãy nói rõ là không tìm thấy thông tin phù hợp -- KHÔNG bịa câu trả lời.

ĐOẠN TRÍCH:
{context}

CÂU HỎI: {query}
"""


async def run_rag_evaluation(
    db: AsyncSession,
    *,
    lesson_id: uuid.UUID,
    query: str,
    top_k: int,
    generate_answer: bool,
    admin_user_id: uuid.UUID,
    chat_provider: ChatProvider | None,
) -> RagEvalResultOut:
    lesson = await db.get(Lesson, lesson_id)
    if lesson is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy bài học này."
        )

    identity = get_ollama_retrieval_identity()
    readiness = await check_lesson_embedding_readiness(db, lesson_id=lesson_id, identity=identity)

    try:
        results = await retrieve_relevant_chunks_by_identity(
            db, lesson_id=lesson_id, query=query, identity=identity, top_k=top_k
        )
    except OllamaEmbeddingError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Không thể tạo embedding cho câu hỏi kiểm thử (Ollama không khả dụng).",
        ) from exc

    retrieved_out = [
        RagEvalRetrievedChunkOut(
            chunkId=chunk.id,
            pageNumber=page.page_number,
            pageTitle=page.title,
            chunkText=chunk.chunk_text,
            similarity=similarity,
        )
        for chunk, page, similarity in results
    ]

    answer: str | None = None
    answer_error: str | None = None
    if generate_answer:
        if not results:
            answer_error = "Không có đoạn trích nào được truy xuất để sinh câu trả lời."
        elif chat_provider is None:
            answer_error = "Không có chat provider để sinh câu trả lời."
        else:
            context = "\n\n".join(chunk.chunk_text for chunk, _page, _sim in results)
            try:
                await check_and_increment_ai_quota(str(admin_user_id))
                system_prompt = _RAG_EVAL_ANSWER_SYSTEM_PROMPT.format(context=context, query=query)
                model_output = await chat_provider.generate_structured(
                    system_prompt=system_prompt,
                    user_prompt=query,
                    response_model=_RagEvalAnswerOutput,
                    user_id=str(admin_user_id),
                )
                answer = model_output.answer
            except HTTPException:
                raise
            except Exception as exc:  # noqa: BLE001 — surfaced as a field, never fails the whole eval
                answer_error = str(exc)[:2000]

    return RagEvalResultOut(
        lessonId=lesson_id,
        embeddingStatus=readiness.status.value,
        embeddingTotalChunks=readiness.total_chunks,
        embeddingReadyChunks=readiness.ready_chunks,
        retrievedChunks=retrieved_out,
        answer=answer,
        answerError=answer_error,
    )


# --- Analytics (read-only, computed from existing rows) -----------------------------


async def get_analytics(db: AsyncSession, *, days: int) -> AiAnalyticsOut:
    today = datetime.now(UTC).date()
    start = today - timedelta(days=days - 1)
    start_dt = datetime(start.year, start.month, start.day, tzinfo=UTC)
    all_days = [start + timedelta(days=i) for i in range(days)]

    async def per_day(ts_col, *where) -> dict[date, int]:
        day = cast(func.timezone("UTC", ts_col), Date)
        rows = await db.execute(
            select(day, func.count()).where(ts_col >= start_dt, *where).group_by(day)
        )
        return {d: c for d, c in rows.all()}

    chat = await per_day(ChatMessage.created_at, ChatMessage.role == ChatRole.USER)
    submissions = await per_day(SpeakingSubmission.submitted_at)
    turns = await per_day(SpeakingSessionTurn.created_at, SpeakingSessionTurn.role == ChatRole.USER)

    activity = [
        AiActivityPointOut(
            date=d.isoformat(),
            chatQuestions=chat.get(d, 0),
            speakingSubmissions=submissions.get(d, 0),
            speakingPartnerTurns=turns.get(d, 0),
        )
        for d in all_days
    ]

    async def grouped(col, *where) -> list[AiCountOut]:
        rows = await db.execute(select(col, func.count()).where(*where).group_by(col).order_by(col))
        return [AiCountOut(key=getattr(k, "value", str(k)), count=c) for k, c in rows.all()]

    grading_in_window = (
        await db.scalar(
            select(func.count())
            .select_from(GradingResult)
            .where(GradingResult.graded_at >= start_dt)
        )
    ) or 0
    usage = [
        AiCountOut(key="chat_questions", count=sum(chat.values())),
        AiCountOut(key="speaking_submissions", count=sum(submissions.values())),
        AiCountOut(key="speaking_partner_turns", count=sum(turns.values())),
        AiCountOut(key="writing_grading", count=grading_in_window),
    ]

    emb_rows = await db.execute(
        select(
            ChunkEmbedding.provider,
            ChunkEmbedding.model,
            ChunkEmbedding.embedding_version,
            func.count(),
        ).group_by(ChunkEmbedding.provider, ChunkEmbedding.model, ChunkEmbedding.embedding_version)
    )

    return AiAnalyticsOut(
        days=days,
        activity=activity,
        usageByFeature=usage,
        speakingSubmissionOutcomes=await grouped(
            SpeakingSubmission.status, SpeakingSubmission.submitted_at >= start_dt
        ),
        speakingTurnOutcomes=await grouped(
            SpeakingSessionTurn.status,
            SpeakingSessionTurn.created_at >= start_dt,
            SpeakingSessionTurn.role == ChatRole.USER,
        ),
        documentStatuses=await grouped(SlideDeck.status),
        embeddingsByIdentity=[
            AiEmbeddingGroupOut(
                provider=str(prov), model=model, embeddingVersion=ver, count=count
            )
            for prov, model, ver, count in emb_rows.all()
        ],
    )
