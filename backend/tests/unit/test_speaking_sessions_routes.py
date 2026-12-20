"""Unit tests for the speaking_sessions API route's exception mapping and
provider wiring (AI Speaking Partner, Phase 1/2) — calls route functions
directly (bypassing FastAPI's DI layer). Verifies the route always passes
`get_ollama_chat_provider()` explicitly (never the removed Gemini default)
and maps Ollama failures to 503, same convention as `api/v1/chat.py`."""

import uuid
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from starlette.datastructures import Headers, UploadFile

from app.api.v1.speaking_sessions import create_speaking_session as create_session_route
from app.api.v1.speaking_sessions import create_speaking_session_turn as create_turn_route
from app.api.v1.speaking_sessions import end_speaking_session as end_session_route
from app.api.v1.speaking_sessions import get_speaking_session as get_session_route
from app.api.v1.speaking_sessions import get_speaking_session_turn as get_turn_route
from app.api.v1.speaking_sessions import get_speaking_session_turn_audio as get_turn_audio_route
from app.api.v1.speaking_sessions import (
    retry_speaking_session_evaluation as retry_evaluation_route,
)
from app.models.enums import ChatRole, CourseLevel, SpeakingSessionStatus, SpeakingSubmissionStatus, UserRole
from app.models.speaking import SpeakingSession, SpeakingSessionTurn
from app.models.user import User
from app.schemas.speaking_session import CreateSpeakingSessionRequest, EndSpeakingSessionRequest
from app.services.ai.ollama_chat_provider import OllamaChatError
from app.services.ai.ollama_embedding_provider import OllamaEmbeddingError


def _make_student() -> User:
    return User(
        id=uuid.uuid4(), email="s@example.com", hashed_password="x",
        full_name="Student", role=UserRole.STUDENT,
    )


def _make_session(*, user_id: uuid.UUID) -> SpeakingSession:
    import datetime as dt

    session = SpeakingSession(
        id=uuid.uuid4(),
        user_id=user_id,
        topic="Ordering food",
        level=CourseLevel.BEGINNER,
        scenario={
            "ai_role": "Waiter",
            "learner_role": "Customer",
            "scenario_description": "d",
            "learning_objectives": ["o1"],
            "stages": [{"name": "Greeting", "goal": "g", "sample_prompts": []}],
            "opening_utterance": "Hello!",
            "help_strategy": "h",
            "completion_criteria": "c",
        },
        current_stage_index=0,
        status=SpeakingSessionStatus.ACTIVE,
        started_at=dt.datetime.now(dt.UTC),
    )
    session.turns = []
    return session


async def test_create_session_route_always_passes_ollama_provider_explicitly() -> None:
    student = _make_student()
    session = _make_session(user_id=student.id)
    sentinel_provider = object()

    with patch(
        "app.api.v1.speaking_sessions.conversation_service.create_session",
        AsyncMock(return_value=(session, [])),
    ) as create_mock, patch(
        "app.api.v1.speaking_sessions.get_ollama_chat_provider",
        return_value=sentinel_provider,
    ):
        await create_session_route(
            payload=CreateSpeakingSessionRequest(topic="Ordering food", level=CourseLevel.BEGINNER),
            db=MagicMock(),
            current_user=student,
        )

    _, kwargs = create_mock.call_args
    assert kwargs["chat_provider"] is sentinel_provider


async def test_create_session_route_maps_ollama_chat_error_to_503_not_500() -> None:
    student = _make_student()
    with patch(
        "app.api.v1.speaking_sessions.conversation_service.create_session",
        AsyncMock(side_effect=OllamaChatError("boom")),
    ), patch("app.api.v1.speaking_sessions.get_ollama_chat_provider", return_value=object()):
        with pytest.raises(HTTPException) as exc_info:
            await create_session_route(
                payload=CreateSpeakingSessionRequest(topic="t", level=CourseLevel.BEGINNER),
                db=MagicMock(),
                current_user=student,
            )
    assert exc_info.value.status_code == 503


async def test_create_session_route_maps_ollama_embedding_error_to_503_not_500() -> None:
    student = _make_student()
    with patch(
        "app.api.v1.speaking_sessions.conversation_service.create_session",
        AsyncMock(side_effect=OllamaEmbeddingError("boom")),
    ), patch("app.api.v1.speaking_sessions.get_ollama_chat_provider", return_value=object()):
        with pytest.raises(HTTPException) as exc_info:
            await create_session_route(
                payload=CreateSpeakingSessionRequest(topic="t", level=CourseLevel.BEGINNER),
                db=MagicMock(),
                current_user=student,
            )
    assert exc_info.value.status_code == 503


async def test_create_session_route_returns_correct_shape_on_success() -> None:
    student = _make_student()
    session = _make_session(user_id=student.id)
    opening_turn = _make_turn_for_route(
        session_id=session.id, role=ChatRole.ASSISTANT,
        status=SpeakingSubmissionStatus.COMPLETED, content="Hello!",
    )

    with patch(
        "app.api.v1.speaking_sessions.conversation_service.create_session",
        AsyncMock(return_value=(session, [opening_turn])),
    ), patch("app.api.v1.speaking_sessions.get_ollama_chat_provider", return_value=object()):
        result = await create_session_route(
            payload=CreateSpeakingSessionRequest(topic="Ordering food", level=CourseLevel.BEGINNER),
            db=MagicMock(),
            current_user=student,
        )

    assert result.topic == "Ordering food"
    assert result.scenario.ai_role == "Waiter"
    assert result.status == SpeakingSessionStatus.ACTIVE
    assert len(result.turns) == 1
    assert result.turns[0].content == "Hello!"


async def test_get_session_route_delegates_to_service_and_returns_shape() -> None:
    student = _make_student()
    session = _make_session(user_id=student.id)

    db = MagicMock()
    with patch(
        "app.api.v1.speaking_sessions.conversation_service.get_session",
        AsyncMock(return_value=(session, [])),
    ) as get_mock:
        result = await get_session_route(session_id=session.id, db=db, current_user=student)

    get_mock.assert_awaited_once_with(db, session_id=session.id, user=student)
    assert result.id == session.id
    assert result.topic == session.topic


# --- Phase 2: turn routes -----------------------------------------------------------


def _upload_file() -> UploadFile:
    return UploadFile(filename="recording.webm", file=BytesIO(b"fake-audio"), headers=Headers({}))


def _make_turn_for_route(*, session_id: uuid.UUID, **overrides) -> SpeakingSessionTurn:
    import datetime as dt

    defaults = dict(
        id=uuid.uuid4(), session_id=session_id, turn_index=0, role=ChatRole.USER,
        status=SpeakingSubmissionStatus.PROCESSING, created_at=dt.datetime.now(dt.UTC),
    )
    defaults.update(overrides)
    return SpeakingSessionTurn(**defaults)


async def test_create_turn_route_enqueues_job_and_returns_processing_status() -> None:
    student = _make_student()
    session = _make_session(user_id=student.id)
    turn = _make_turn_for_route(session_id=session.id)
    db = MagicMock()
    pool = MagicMock()
    pool.enqueue_job = AsyncMock()

    with patch(
        "app.api.v1.speaking_sessions.conversation_service.get_session",
        AsyncMock(return_value=(session, [])),
    ), patch(
        "app.api.v1.speaking_sessions.conversation_service.create_learner_turn",
        AsyncMock(return_value=turn),
    ) as create_turn_mock, patch(
        "app.api.v1.speaking_sessions.get_arq_pool", AsyncMock(return_value=pool)
    ):
        result = await create_turn_route(
            session_id=session.id, audio_file=_upload_file(), db=db, current_user=student
        )

    create_turn_mock.assert_awaited_once()
    assert create_turn_mock.call_args.args[0] is db
    assert create_turn_mock.call_args.kwargs["session"] is session
    pool.enqueue_job.assert_awaited_once_with("process_speaking_session_turn_task", str(turn.id))
    assert result.turn_id == turn.id
    assert result.status == SpeakingSubmissionStatus.PROCESSING


async def test_create_turn_route_rejects_cross_user_session() -> None:
    student = _make_student()
    other_owner_id = uuid.uuid4()
    session = _make_session(user_id=other_owner_id)

    with patch(
        "app.api.v1.speaking_sessions.conversation_service.get_session",
        AsyncMock(side_effect=HTTPException(status_code=403, detail="forbidden")),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await create_turn_route(
                session_id=session.id, audio_file=_upload_file(), db=MagicMock(), current_user=student
            )

    assert exc_info.value.status_code == 403


async def test_get_turn_route_returns_404_when_turn_not_in_session() -> None:
    student = _make_student()
    session = _make_session(user_id=student.id)

    with patch(
        "app.api.v1.speaking_sessions.conversation_service.get_session",
        AsyncMock(return_value=(session, [])),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await get_turn_route(
                session_id=session.id, turn_id=uuid.uuid4(), db=MagicMock(), current_user=student
            )

    assert exc_info.value.status_code == 404


async def test_get_turn_route_returns_matching_turn() -> None:
    student = _make_student()
    session = _make_session(user_id=student.id)
    turn = _make_turn_for_route(
        session_id=session.id, status=SpeakingSubmissionStatus.COMPLETED, content="hello"
    )

    with patch(
        "app.api.v1.speaking_sessions.conversation_service.get_session",
        AsyncMock(return_value=(session, [turn])),
    ):
        result = await get_turn_route(
            session_id=session.id, turn_id=turn.id, db=MagicMock(), current_user=student
        )

    assert result.id == turn.id
    assert result.content == "hello"


async def test_end_session_route_delegates_and_returns_ended_shape() -> None:
    student = _make_student()
    session = _make_session(user_id=student.id)
    ended_session = _make_session(user_id=student.id)
    ended_session.status = SpeakingSessionStatus.ENDED

    with patch(
        "app.api.v1.speaking_sessions.conversation_service.get_session",
        AsyncMock(return_value=(session, [])),
    ), patch(
        "app.api.v1.speaking_sessions.conversation_service.end_session",
        AsyncMock(return_value=ended_session),
    ) as end_mock:
        result = await end_session_route(
            session_id=session.id,
            payload=EndSpeakingSessionRequest(reason="learner_ended"),
            db=MagicMock(),
            current_user=student,
        )

    end_mock.assert_awaited_once()
    assert end_mock.call_args.kwargs["reason"] == "learner_ended"
    assert end_mock.call_args.kwargs["turns"] == []
    assert end_mock.call_args.kwargs["chat_provider"] is not None
    assert result.status == SpeakingSessionStatus.ENDED
    assert result.evaluation is None
    assert result.evaluation_error is None


async def test_retry_evaluation_route_delegates_and_returns_evaluation() -> None:
    student = _make_student()
    session = _make_session(user_id=student.id)
    evaluated_session = _make_session(user_id=student.id)
    evaluated_session.status = SpeakingSessionStatus.ENDED
    # Matches exactly what `evaluation.model_dump(mode="json")` produces in
    # `conversation_service._run_evaluation_and_update()` -- `SpeakingSessionEvaluation`
    # is a plain BaseModel (not CamelModel), so this is snake_case, same as
    # what's actually persisted in the JSONB column.
    evaluated_session.evaluation = {
        "overall_score": 80,
        "max_score": 100,
        "rubric_breakdown": [
            {"category": "topic_relevance", "score": 20, "max_score": 25, "feedback": "f"},
            {"category": "clarity_coherence", "score": 20, "max_score": 25, "feedback": "f"},
            {"category": "grammar_vocabulary", "score": 20, "max_score": 25, "feedback": "f"},
            {"category": "contextual_responsiveness", "score": 20, "max_score": 25, "feedback": "f"},
        ],
        "objectives_met": ["o1"],
        "objectives_not_met": [],
        "suggestions": ["s1"],
        "natural_phrasing_examples": [],
        "overall_summary": "Good job.",
    }
    evaluated_session.evaluation_error = None

    with patch(
        "app.api.v1.speaking_sessions.conversation_service.get_session",
        AsyncMock(return_value=(session, [])),
    ), patch(
        "app.api.v1.speaking_sessions.conversation_service.retry_evaluation",
        AsyncMock(return_value=evaluated_session),
    ) as retry_mock:
        result = await retry_evaluation_route(
            session_id=session.id, db=MagicMock(), current_user=student
        )

    retry_mock.assert_awaited_once()
    assert retry_mock.call_args.kwargs["chat_provider"] is not None
    assert result.evaluation is not None
    assert result.evaluation.overall_summary == "Good job."
    assert result.evaluation.objectives_met == ["o1"]


# --- Phase 3: audio route ------------------------------------------------------------


async def test_get_turn_audio_route_returns_404_when_turn_has_no_audio() -> None:
    student = _make_student()
    session = _make_session(user_id=student.id)
    turn = _make_turn_for_route(session_id=session.id, ai_audio_path=None)

    with patch(
        "app.api.v1.speaking_sessions.conversation_service.get_session",
        AsyncMock(return_value=(session, [turn])),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await get_turn_audio_route(
                session_id=session.id, turn_id=turn.id, db=MagicMock(), current_user=student
            )

    assert exc_info.value.status_code == 404


async def test_get_turn_audio_route_returns_404_when_turn_not_in_session() -> None:
    student = _make_student()
    session = _make_session(user_id=student.id)

    with patch(
        "app.api.v1.speaking_sessions.conversation_service.get_session",
        AsyncMock(return_value=(session, [])),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await get_turn_audio_route(
                session_id=session.id, turn_id=uuid.uuid4(), db=MagicMock(), current_user=student
            )

    assert exc_info.value.status_code == 404


async def test_get_turn_audio_route_returns_wav_bytes_when_available() -> None:
    student = _make_student()
    session = _make_session(user_id=student.id)
    turn = _make_turn_for_route(
        session_id=session.id, ai_audio_path="speaking_sessions/s/turn-1-ai.wav"
    )

    with patch(
        "app.api.v1.speaking_sessions.conversation_service.get_session",
        AsyncMock(return_value=(session, [turn])),
    ), patch(
        "app.api.v1.speaking_sessions.storage_service.read_bytes",
        return_value=b"fake-wav-bytes",
    ) as read_mock:
        response = await get_turn_audio_route(
            session_id=session.id, turn_id=turn.id, db=MagicMock(), current_user=student
        )

    read_mock.assert_called_once_with("speaking_sessions/s/turn-1-ai.wav")
    assert response.body == b"fake-wav-bytes"
    assert response.media_type == "audio/wav"
