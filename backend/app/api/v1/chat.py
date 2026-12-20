import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import require_active_role
from app.db.session import get_db
from app.models.enums import UserRole
from app.models.user import User
from app.schemas.chat import ChatFeedbackRequest, ChatMessageOut, ChatSendRequest, ChatSessionOut
from app.services.ai import chat_service
from app.services.ai.chat_service import ChatInFlightError, LessonEmbeddingNotReadyError, LessonNotFoundError
from app.services.ai.embedding_config import get_ollama_retrieval_identity
from app.services.ai.ollama_chat_provider import OllamaChatError, get_ollama_chat_provider
from app.services.ai.ollama_embedding_provider import OllamaEmbeddingError

router = APIRouter(tags=["chat"])


@router.post("/lessons/{lesson_id}/chat", response_model=ChatMessageOut)
async def send_chat_message(
    lesson_id: uuid.UUID,
    payload: ChatSendRequest,
    db: AsyncSession = Depends(get_db),
    # LOCAL-AI-12D: AI Tutor is available to any role that can view the
    # lesson (see assert_can_view_lesson in lesson_service.py, which already
    # bypasses enrollment for TEACHER/ADMIN) -- previously STUDENT-only,
    # which rejected TEACHER/ADMIN with a 403 even though they could view
    # the same lesson's slides. Lesson-level access is still enforced
    # separately inside send_chat_message() via assert_can_view_lesson();
    # this only widens WHO may call the endpoint at all.
    current_user: User = Depends(require_active_role(UserRole.STUDENT, UserRole.TEACHER, UserRole.ADMIN)),
) -> ChatMessageOut:
    try:
        return await chat_service.send_chat_message(
            db,
            user=current_user,
            lesson_id=lesson_id,
            prompt=payload.prompt,
            current_slide_page=payload.current_slide_page,
            session_id=payload.session_id,
            message_id=payload.message_id,
            mode=payload.mode,
            # LOCAL-CHAT-01: AI Tutor's answer generation is routed to the
            # local Ollama chat provider here, at this single call site.
            # Writing grading and Speaking evaluation's production pipeline
            # were migrated the same way at their own call sites
            # (LOCAL-AI-05A, LOCAL-AI-11C-3) — unrelated to this route.
            # `chat_service.send_chat_message()`'s `chat_provider` is a
            # REQUIRED argument (2026-10-28 provider hardening) — this is
            # the only production caller and must always supply it.
            chat_provider=get_ollama_chat_provider(),
            # LOCAL-RAG-15A-2: retrieval is now routed to the local Ollama
            # identity too, at this single call site — never `None`, so
            # chat_service.send_chat_message can no longer take the legacy
            # retrieval branch from this route (and that branch's own
            # `provider` argument is required with no default now anyway,
            # see rag_service.py).
            retrieval_identity=get_ollama_retrieval_identity(),
        )
    except LessonNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except LessonEmbeddingNotReadyError as exc:
        # Fail closed: the lesson exists but isn't (fully) embedded under
        # the Ollama identity yet — never falls back to the legacy OpenAI
        # retrieval path. Reuses 503 (same status already used for a
        # transiently-unavailable Ollama provider below) rather than
        # introducing a new status code, since both are "AI Tutor cannot
        # answer right now" from the caller's point of view.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Nội dung AI cho bài học này chưa sẵn sàng, vui lòng thử lại sau.",
        ) from exc
    except OllamaChatError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Trợ giảng AI đang tạm thời không khả dụng, vui lòng thử lại sau.",
        ) from exc
    except OllamaEmbeddingError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Trợ giảng AI đang tạm thời không khả dụng, vui lòng thử lại sau.",
        ) from exc


@router.post("/lessons/{lesson_id}/chat/stream")
async def stream_chat_message(
    lesson_id: uuid.UUID,
    payload: ChatSendRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.STUDENT, UserRole.TEACHER, UserRole.ADMIN)),
) -> StreamingResponse:
    """Round 17: the same AI tutor turn as POST /lessons/{id}/chat, streamed as Server-Sent Events (see chat_service.stream_chat_message).
    Same authorization, validation, quota, model and persistence; `messageId` is required so that a turn is generated at most once."""
    if payload.message_id is None:
        raise HTTPException(status_code=422, detail="messageId là bắt buộc khi nhận câu trả lời dạng luồng.")
    try:
        events = await chat_service.stream_chat_message(
            db,
            user=current_user,
            lesson_id=lesson_id,
            prompt=payload.prompt,
            current_slide_page=payload.current_slide_page,
            session_id=payload.session_id,
            message_id=payload.message_id,
            mode=payload.mode,
            chat_provider=get_ollama_chat_provider(),
            retrieval_identity=get_ollama_retrieval_identity(),
        )
    except ChatInFlightError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Câu hỏi này đang được trả lời, vui lòng chờ.") from exc
    except LessonNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except LessonEmbeddingNotReadyError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Nội dung AI cho bài học này chưa sẵn sàng, vui lòng thử lại sau.") from exc
    except (OllamaChatError, OllamaEmbeddingError) as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Trợ giảng AI đang tạm thời không khả dụng, vui lòng thử lại sau.") from exc
    return StreamingResponse(
        events,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@router.get("/lessons/{lesson_id}/chat/history", response_model=list[ChatSessionOut])
async def get_chat_history(
    lesson_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    # LOCAL-AI-12D: see send_chat_message's comment above.
    current_user: User = Depends(require_active_role(UserRole.STUDENT, UserRole.TEACHER, UserRole.ADMIN)),
) -> list[ChatSessionOut]:
    return await chat_service.get_chat_history(db, user=current_user, lesson_id=lesson_id)


@router.post("/chat/messages/{message_id}/feedback")
async def send_message_feedback(
    message_id: uuid.UUID,
    payload: ChatFeedbackRequest,
    db: AsyncSession = Depends(get_db),
    # LOCAL-AI-12D: see send_chat_message's comment above.
    current_user: User = Depends(require_active_role(UserRole.STUDENT, UserRole.TEACHER, UserRole.ADMIN)),
) -> dict[str, bool]:
    try:
        await chat_service.set_message_feedback(
            db, user=current_user, message_id=message_id, rating=payload.rating.value
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return {"success": True}
