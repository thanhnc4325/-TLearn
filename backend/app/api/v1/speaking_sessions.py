"""AI Speaking Partner — conversation session routes
(SPEAKING_AI_IMPLEMENTATION_PLAN.md Phase 1). Deliberately a NEW router,
separate from `speaking.py` (the existing `/speaking/submissions*` routes,
untouched by this feature, per the plan's decision log item 6/7 and the
explicit constraint not to break the old API)."""

import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import require_role
from app.db.session import get_db
from app.models.enums import UserRole
from app.models.user import User
from app.schemas.speaking_session import (
    CreateSpeakingSessionRequest,
    CreateSpeakingTurnResponse,
    EndSpeakingSessionRequest,
    SpeakingSessionHistoryPageOut,
    SpeakingSessionOut,
    SpeakingSessionTurnOut,
)
from app.services.ai.ollama_chat_provider import OllamaChatError, get_ollama_chat_provider
from app.services.ai.ollama_embedding_provider import OllamaEmbeddingError
from app.services.speaking import conversation_service
from app.services.storage_service import storage_service
from app.workers.pool import get_arq_pool

router = APIRouter(tags=["speaking-sessions"])


def _turn_to_out(turn) -> SpeakingSessionTurnOut:
    return SpeakingSessionTurnOut.model_validate(
        {
            "id": turn.id,
            "turnIndex": turn.turn_index,
            "role": turn.role,
            "status": turn.status,
            "content": turn.content,
            "processingError": turn.processing_error,
            "createdAt": turn.created_at,
            "hasAudio": turn.ai_audio_path is not None,
        }
    )


def _to_out(session, turns: list) -> SpeakingSessionOut:
    return SpeakingSessionOut.model_validate(
        {
            "id": session.id,
            "topic": session.topic,
            "level": session.level,
            "scenario": session.scenario,
            "currentStageIndex": session.current_stage_index,
            "status": session.status,
            "endReason": session.end_reason,
            "startedAt": session.started_at,
            "endedAt": session.ended_at,
            "turns": [
                {
                    "id": t.id,
                    "turnIndex": t.turn_index,
                    "role": t.role,
                    "status": t.status,
                    "content": t.content,
                    "processingError": t.processing_error,
                    "createdAt": t.created_at,
                    "hasAudio": t.ai_audio_path is not None,
                }
                for t in turns
            ],
            "evaluation": session.evaluation,
            "evaluationError": session.evaluation_error,
        }
    )


@router.get("/speaking/sessions/history", response_model=SpeakingSessionHistoryPageOut)
async def list_speaking_session_history(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    # AI Speaking Partner (ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md) --
    # the one explicit exception to the account-activation policy: both
    # Student and Teacher get full access here regardless of
    # account_status (PENDING_ACTIVATION or ACTIVE), hence plain
    # `require_role`, never `require_active_role`. Widened from
    # STUDENT-only to also include TEACHER, a deliberate scope expansion
    # this task required (Teacher previously had zero access to this
    # feature at all).
    current_user: User = Depends(require_role(UserRole.STUDENT, UserRole.TEACHER)),
) -> SpeakingSessionHistoryPageOut:
    return await conversation_service.list_sessions_for_user(
        db, user=current_user, page=page, page_size=page_size
    )


@router.post(
    "/speaking/sessions",
    response_model=SpeakingSessionOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_speaking_session(
    payload: CreateSpeakingSessionRequest,
    db: AsyncSession = Depends(get_db),
    # AI Speaking Partner (ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md) --
    # the one explicit exception to the account-activation policy: both
    # Student and Teacher get full access here regardless of
    # account_status (PENDING_ACTIVATION or ACTIVE), hence plain
    # `require_role`, never `require_active_role`. Widened from
    # STUDENT-only to also include TEACHER, a deliberate scope expansion
    # this task required (Teacher previously had zero access to this
    # feature at all).
    current_user: User = Depends(require_role(UserRole.STUDENT, UserRole.TEACHER)),
) -> SpeakingSessionOut:
    try:
        session, turns = await conversation_service.create_session(
            db,
            user=current_user,
            topic=payload.topic,
            level=payload.level,
            chat_provider=get_ollama_chat_provider(),
        )
    except OllamaChatError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AI Speaking Partner đang tạm thời không khả dụng, vui lòng thử lại sau.",
        ) from exc
    except OllamaEmbeddingError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AI Speaking Partner đang tạm thời không khả dụng, vui lòng thử lại sau.",
        ) from exc
    return _to_out(session, turns=turns)


@router.get("/speaking/sessions/{session_id}", response_model=SpeakingSessionOut)
async def get_speaking_session(
    session_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    # AI Speaking Partner (ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md) --
    # the one explicit exception to the account-activation policy: both
    # Student and Teacher get full access here regardless of
    # account_status (PENDING_ACTIVATION or ACTIVE), hence plain
    # `require_role`, never `require_active_role`. Widened from
    # STUDENT-only to also include TEACHER, a deliberate scope expansion
    # this task required (Teacher previously had zero access to this
    # feature at all).
    current_user: User = Depends(require_role(UserRole.STUDENT, UserRole.TEACHER)),
) -> SpeakingSessionOut:
    session, turns = await conversation_service.get_session(
        db, session_id=session_id, user=current_user
    )
    return _to_out(session, turns=turns)


@router.post(
    "/speaking/sessions/{session_id}/turns",
    response_model=CreateSpeakingTurnResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_speaking_session_turn(
    session_id: uuid.UUID,
    audio_file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    # AI Speaking Partner (ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md) --
    # the one explicit exception to the account-activation policy: both
    # Student and Teacher get full access here regardless of
    # account_status (PENDING_ACTIVATION or ACTIVE), hence plain
    # `require_role`, never `require_active_role`. Widened from
    # STUDENT-only to also include TEACHER, a deliberate scope expansion
    # this task required (Teacher previously had zero access to this
    # feature at all).
    current_user: User = Depends(require_role(UserRole.STUDENT, UserRole.TEACHER)),
) -> CreateSpeakingTurnResponse:
    """Phase 2 — submits ONE learner turn's audio. Processing (Vosk ->
    Ollama reply) happens asynchronously in the worker (one arq job per
    turn, decision 4), exactly like the existing `/speaking/submissions`
    flow's own create->enqueue->poll shape."""
    session, _turns = await conversation_service.get_session(
        db, session_id=session_id, user=current_user
    )
    turn = await conversation_service.create_learner_turn(db, session=session, file=audio_file)

    pool = await get_arq_pool()
    await pool.enqueue_job("process_speaking_session_turn_task", str(turn.id))

    return CreateSpeakingTurnResponse(turn_id=turn.id, status=turn.status)


@router.get(
    "/speaking/sessions/{session_id}/turns/{turn_id}",
    response_model=SpeakingSessionTurnOut,
)
async def get_speaking_session_turn(
    session_id: uuid.UUID,
    turn_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    # AI Speaking Partner (ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md) --
    # the one explicit exception to the account-activation policy: both
    # Student and Teacher get full access here regardless of
    # account_status (PENDING_ACTIVATION or ACTIVE), hence plain
    # `require_role`, never `require_active_role`. Widened from
    # STUDENT-only to also include TEACHER, a deliberate scope expansion
    # this task required (Teacher previously had zero access to this
    # feature at all).
    current_user: User = Depends(require_role(UserRole.STUDENT, UserRole.TEACHER)),
) -> SpeakingSessionTurnOut:
    """Poll target for a single learner turn's own processing status.
    Ownership is checked via the session (`get_session` already 403s a
    non-owner) -- a turn has no independent owner of its own."""
    _session, turns = await conversation_service.get_session(
        db, session_id=session_id, user=current_user
    )
    turn = next((t for t in turns if t.id == turn_id), None)
    if turn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy lượt nói này.")
    return _turn_to_out(turn)


@router.post("/speaking/sessions/{session_id}/end", response_model=SpeakingSessionOut)
async def end_speaking_session(
    session_id: uuid.UUID,
    payload: EndSpeakingSessionRequest = EndSpeakingSessionRequest(),
    db: AsyncSession = Depends(get_db),
    # AI Speaking Partner (ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md) --
    # the one explicit exception to the account-activation policy: both
    # Student and Teacher get full access here regardless of
    # account_status (PENDING_ACTIVATION or ACTIVE), hence plain
    # `require_role`, never `require_active_role`. Widened from
    # STUDENT-only to also include TEACHER, a deliberate scope expansion
    # this task required (Teacher previously had zero access to this
    # feature at all).
    current_user: User = Depends(require_role(UserRole.STUDENT, UserRole.TEACHER)),
) -> SpeakingSessionOut:
    session, turns = await conversation_service.get_session(
        db, session_id=session_id, user=current_user
    )
    session = await conversation_service.end_session(
        db,
        session=session,
        turns=turns,
        reason=payload.reason,
        chat_provider=get_ollama_chat_provider(),
    )
    return _to_out(session, turns=turns)


@router.post("/speaking/sessions/{session_id}/evaluate", response_model=SpeakingSessionOut)
async def retry_speaking_session_evaluation(
    session_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    # AI Speaking Partner (ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md) --
    # the one explicit exception to the account-activation policy: both
    # Student and Teacher get full access here regardless of
    # account_status (PENDING_ACTIVATION or ACTIVE), hence plain
    # `require_role`, never `require_active_role`. Widened from
    # STUDENT-only to also include TEACHER, a deliberate scope expansion
    # this task required (Teacher previously had zero access to this
    # feature at all).
    current_user: User = Depends(require_role(UserRole.STUDENT, UserRole.TEACHER)),
) -> SpeakingSessionOut:
    """Phase 5 — (re-)runs evaluation for an already-ended session. Covers
    both: a session auto-ended by `create_learner_turn()`'s turn/duration
    limit (which never evaluates automatically, to keep that request
    fast -- see `conversation_service._mark_ended()`'s own docstring), and
    retrying after a genuine evaluation failure (`evaluationError` set).
    404/403 via `get_session()`; 409 if the session is still active."""
    session, turns = await conversation_service.get_session(
        db, session_id=session_id, user=current_user
    )
    session = await conversation_service.retry_evaluation(
        db, session=session, turns=turns, chat_provider=get_ollama_chat_provider()
    )
    return _to_out(session, turns=turns)


@router.get("/speaking/sessions/{session_id}/turns/{turn_id}/audio")
async def get_speaking_session_turn_audio(
    session_id: uuid.UUID,
    turn_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    # AI Speaking Partner (ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md) --
    # the one explicit exception to the account-activation policy: both
    # Student and Teacher get full access here regardless of
    # account_status (PENDING_ACTIVATION or ACTIVE), hence plain
    # `require_role`, never `require_active_role`. Widened from
    # STUDENT-only to also include TEACHER, a deliberate scope expansion
    # this task required (Teacher previously had zero access to this
    # feature at all).
    current_user: User = Depends(require_role(UserRole.STUDENT, UserRole.TEACHER)),
) -> Response:
    """Phase 3 (TTS) — serves the AI turn's synthesized WAV, same binary-
    response pattern as `GET /lessons/{id}/slides/{page}`'s image endpoint.
    404s (not a 500) when the turn has no audio yet -- either genuinely
    not an AI turn, still processing, or TTS failed for it (see
    conversation_service.process_turn()'s non-fatal TTS handling) --
    the frontend is expected to fall back to text-only display, never to
    treat this as an unexpected error."""
    _session, turns = await conversation_service.get_session(
        db, session_id=session_id, user=current_user
    )
    turn = next((t for t in turns if t.id == turn_id), None)
    if turn is None or turn.ai_audio_path is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không có âm thanh cho lượt này."
        )
    audio_bytes = storage_service.read_bytes(turn.ai_audio_path)
    return Response(content=audio_bytes, media_type="audio/wav")
