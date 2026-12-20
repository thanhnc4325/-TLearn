"""Unit tests for conversation_service's Phase 2 turn loop
(create_learner_turn / process_turn / end_session) — every external
dependency (storage, ffmpeg, Vosk, Ollama, DB) is mocked. Mirrors
test_speaking_pipeline.py's own conventions (patches each dependency at
conversation_service's own module namespace, since it imports them all at
module level) and its central guarantee: ANY ordinary failure at ANY stage
lands the TURN in FAILED with a processing_error, and never kills the
session (status stays ACTIVE) or raises out of the task."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from starlette.datastructures import Headers, UploadFile

from tests.unit.audio_fixtures import valid_audio

from app.models.enums import ChatRole, CourseLevel, SpeakingSessionStatus, SpeakingSubmissionStatus
from app.models.speaking import SpeakingSession, SpeakingSessionTurn
from app.schemas.speaking_session import AiTurnReply
from app.services.ai.ollama_chat_provider import OllamaChatError
from app.services.speaking import conversation_service
from app.services.speaking.audio_processing import AudioProcessingError, SilentAudioError
from app.services.speaking.vosk_transcription_service import (
    TranscriptResult,
    TranscriptWord,
    VoskTranscriptionError,
)


def _make_session(**overrides) -> SpeakingSession:
    defaults = dict(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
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
        started_at=datetime.now(UTC),
    )
    defaults.update(overrides)
    return SpeakingSession(**defaults)


def _make_turn(**overrides) -> SpeakingSessionTurn:
    defaults = dict(
        id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        turn_index=0,
        role=ChatRole.USER,
        status=SpeakingSubmissionStatus.PROCESSING,
        audio_file_path="speaking_sessions/s/turn-0.webm",
    )
    defaults.update(overrides)
    return SpeakingSessionTurn(**defaults)


def _upload_file(*, filename: str = "recording.webm", content: bytes | None = None) -> UploadFile:
    content = valid_audio("webm") if content is None else content
    return UploadFile(filename=filename, file=BytesIO(content), headers=Headers({}))


def _mock_db(*, get_by_model: dict | None = None, execute_rows: list | None = None) -> MagicMock:
    get_by_model = get_by_model or {}
    db = MagicMock()

    async def _get(model, _id):
        return get_by_model.get(model.__name__)

    db.get = AsyncMock(side_effect=_get)
    db.add = MagicMock()
    db.flush = AsyncMock()
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    db.refresh = AsyncMock()
    execute_result = MagicMock()
    execute_result.scalars.return_value.all.return_value = execute_rows or []
    db.execute = AsyncMock(return_value=execute_result)
    return db


# --- create_learner_turn -----------------------------------------------------------


async def test_create_learner_turn_rejects_when_session_not_active() -> None:
    session = _make_session(status=SpeakingSessionStatus.ENDED)
    db = _mock_db()

    with pytest.raises(HTTPException) as exc_info:
        await conversation_service.create_learner_turn(db, session=session, file=_upload_file())

    assert exc_info.value.status_code == 409


async def test_create_learner_turn_auto_ends_and_rejects_when_expired() -> None:
    session = _make_session(
        started_at=datetime.now(UTC)
        - timedelta(minutes=conversation_service.MAX_SESSION_DURATION_MINUTES + 1)
    )
    db = _mock_db()

    with pytest.raises(HTTPException) as exc_info:
        await conversation_service.create_learner_turn(db, session=session, file=_upload_file())

    assert exc_info.value.status_code == 409
    assert session.status == SpeakingSessionStatus.ENDED
    assert session.end_reason == "max_duration_reached"


async def test_create_learner_turn_auto_ends_and_rejects_when_max_turns_reached() -> None:
    session = _make_session()
    existing_turns = [
        _make_turn(turn_index=i) for i in range(conversation_service.MAX_TURNS_PER_SESSION)
    ]
    db = _mock_db(execute_rows=existing_turns)

    with pytest.raises(HTTPException) as exc_info:
        await conversation_service.create_learner_turn(db, session=session, file=_upload_file())

    assert exc_info.value.status_code == 409
    assert session.status == SpeakingSessionStatus.ENDED
    assert session.end_reason == "max_turns_reached"


async def test_create_learner_turn_rejects_unsupported_extension() -> None:
    session = _make_session()
    db = _mock_db()

    with pytest.raises(HTTPException) as exc_info:
        await conversation_service.create_learner_turn(
            db, session=session, file=_upload_file(filename="recording.mp4")
        )

    assert exc_info.value.status_code == 415


async def test_create_learner_turn_rejects_empty_file() -> None:
    session = _make_session()
    db = _mock_db()

    with pytest.raises(HTTPException) as exc_info:
        await conversation_service.create_learner_turn(
            db, session=session, file=_upload_file(content=b"")
        )

    assert exc_info.value.status_code == 422


async def test_create_learner_turn_persists_and_saves_audio() -> None:
    session = _make_session()
    db = _mock_db()

    with patch(
        "app.services.speaking.conversation_service.storage_service.save_bytes",
        return_value="speaking_sessions/s/turn-0.webm",
    ) as save_mock:
        turn = await conversation_service.create_learner_turn(
            db, session=session, file=_upload_file()
        )

    assert turn.turn_index == 0
    assert turn.role == ChatRole.USER
    assert turn.status == SpeakingSubmissionStatus.PROCESSING
    assert turn.audio_file_path == "speaking_sessions/s/turn-0.webm"
    save_mock.assert_called_once()
    db.add.assert_called_once()


async def test_create_learner_turn_maps_concurrent_turn_index_race_to_409() -> None:
    """Phase 4 concurrency-safety requirement: two requests racing for the
    same session both compute the same `turn_index` from their own read;
    the DB's own UNIQUE constraint (uq_speaking_session_turns_order)
    catches the loser -- this must surface as a clear, recoverable 409,
    never a raw 500, and the turn must never be left half-inserted."""
    from sqlalchemy.exc import IntegrityError

    session = _make_session()
    db = _mock_db()
    db.flush = AsyncMock(
        side_effect=IntegrityError(
            "duplicate key value violates unique constraint "
            '"uq_speaking_session_turns_order"',
            params=None,
            orig=Exception("duplicate key"),
        )
    )

    with pytest.raises(HTTPException) as exc_info:
        await conversation_service.create_learner_turn(db, session=session, file=_upload_file())

    assert exc_info.value.status_code == 409
    db.rollback.assert_awaited_once()
    db.commit.assert_not_awaited()


# --- end_session --------------------------------------------------------------------


async def test_end_session_sets_fields() -> None:
    session = _make_session()
    db = _mock_db()
    provider = _FakeChatProvider(result=None)

    with patch(
        "app.services.speaking.conversation_service.evaluate_session",
        AsyncMock(side_effect=conversation_service.NoTurnsToEvaluateError()),
    ):
        result = await conversation_service.end_session(
            db, session=session, turns=[], reason="learner_ended", chat_provider=provider
        )

    assert result.status == SpeakingSessionStatus.ENDED
    assert result.end_reason == "learner_ended"
    assert result.ended_at is not None
    assert result.evaluation is None
    assert result.evaluation_error is None
    db.commit.assert_awaited_once()


async def test_end_session_is_idempotent_does_not_overwrite_reason() -> None:
    original_ended_at = datetime.now(UTC) - timedelta(minutes=5)
    session = _make_session(
        status=SpeakingSessionStatus.ENDED,
        end_reason="max_turns_reached",
        ended_at=original_ended_at,
    )
    db = _mock_db()
    provider = _FakeChatProvider(result=None)

    result = await conversation_service.end_session(
        db, session=session, turns=[], reason="learner_ended", chat_provider=provider
    )

    assert result.end_reason == "max_turns_reached"
    assert result.ended_at == original_ended_at
    db.commit.assert_not_awaited()


# --- process_turn: not-found guards -------------------------------------------------


async def test_process_turn_noop_when_turn_not_found() -> None:
    db = _mock_db(get_by_model={})
    await conversation_service.process_turn(db, turn_id=uuid.uuid4())
    db.commit.assert_not_awaited()


async def test_process_turn_noop_when_session_not_found() -> None:
    turn = _make_turn()
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn})
    await conversation_service.process_turn(db, turn_id=turn.id)
    db.commit.assert_not_awaited()


# --- process_turn: audio/transcription failure paths (turn FAILED, session untouched) --


def _patched_pipeline_deps(*, normalize_result=b"wav-bytes", validate_side_effect=None,
                            transcribe_result=None, transcribe_side_effect=None):
    patches = [
        patch(
            "app.services.speaking.conversation_service.storage_service.read_bytes",
            return_value=b"raw-audio",
        ),
        patch(
            "app.services.speaking.conversation_service.normalize_to_wav",
            AsyncMock(return_value=normalize_result),
        ),
        patch(
            "app.services.speaking.conversation_service.validate_normalized_audio",
            MagicMock(side_effect=validate_side_effect),
        ),
        patch(
            "app.services.speaking.conversation_service.transcribe",
            AsyncMock(
                return_value=transcribe_result, side_effect=transcribe_side_effect
            ),
        ),
    ]
    return patches


async def _run_with_patches(patches, coro):
    for p in patches:
        p.start()
    try:
        return await coro
    finally:
        for p in patches:
            p.stop()


async def test_process_turn_marks_failed_on_silence() -> None:
    session = _make_session()
    turn = _make_turn(session_id=session.id)
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session})

    patches = _patched_pipeline_deps(validate_side_effect=SilentAudioError("silent"))
    await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    assert turn.status == SpeakingSubmissionStatus.FAILED
    assert "im lặng" in turn.processing_error
    # BUG-02 fix: the raw SilentAudioError text (e.g. rms/threshold figures)
    # is never embedded in the learner-facing message.
    assert "silent" not in turn.processing_error
    assert session.status == SpeakingSessionStatus.ACTIVE  # session untouched


async def test_process_turn_marks_failed_on_normalization_error() -> None:
    session = _make_session()
    turn = _make_turn(session_id=session.id)
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session})

    with patch(
        "app.services.speaking.conversation_service.storage_service.read_bytes",
        return_value=b"raw-audio",
    ), patch(
        "app.services.speaking.conversation_service.normalize_to_wav",
        AsyncMock(side_effect=AudioProcessingError("ffmpeg failed")),
    ):
        await conversation_service.process_turn(db, turn_id=turn.id)

    assert turn.status == SpeakingSubmissionStatus.FAILED
    # BUG-02 fix (ROUND6_BUGFIX_REPORT.md): the learner-facing message is a
    # short, safe string -- never the underlying AudioProcessingError's own
    # text (which could be raw ffmpeg stderr: library banners, internal
    # /tmp paths, the exact ffmpeg command).
    assert turn.processing_error == (
        "Không thể xử lý file âm thanh. Vui lòng kiểm tra định dạng ghi âm và thử lại."
    )
    assert "ffmpeg" not in turn.processing_error


async def test_process_turn_marks_failed_on_vosk_error() -> None:
    session = _make_session()
    turn = _make_turn(session_id=session.id)
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session})

    patches = _patched_pipeline_deps(transcribe_side_effect=VoskTranscriptionError("vosk down"))
    await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    assert turn.status == SpeakingSubmissionStatus.FAILED
    # BUG-02 fix: short, safe message -- never the raw VoskTranscriptionError text.
    assert turn.processing_error == "Không thể nhận dạng giọng nói, vui lòng thử lại."
    assert "vosk down" not in turn.processing_error


async def test_process_turn_marks_failed_on_empty_transcript() -> None:
    session = _make_session()
    turn = _make_turn(session_id=session.id)
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session})

    patches = _patched_pipeline_deps(transcribe_result=TranscriptResult(text="   ", words=[]))
    await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    assert turn.status == SpeakingSubmissionStatus.FAILED
    assert "Không nhận dạng được" in turn.processing_error


async def test_process_turn_marks_failed_on_too_short_transcript() -> None:
    session = _make_session()
    turn = _make_turn(session_id=session.id)
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session})

    patches = _patched_pipeline_deps(transcribe_result=TranscriptResult(text="hi", words=[]))
    await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    assert turn.status == SpeakingSubmissionStatus.FAILED
    assert "quá ngắn" in turn.processing_error


# --- process_turn: success path + AI reply, including AI-failure isolation ------------


class _FakeChatProvider:
    def __init__(self, result=None, side_effect=None) -> None:
        self.generate_structured = AsyncMock(return_value=result, side_effect=side_effect)


def _success_transcript() -> TranscriptResult:
    return TranscriptResult(
        text="I would like to order a pizza please",
        words=[
            TranscriptWord(word="pizza", start=0.0, end=0.3, confidence=0.95),
        ],
    )


async def test_process_turn_full_success_creates_completed_ai_turn() -> None:
    session = _make_session()
    turn = _make_turn(session_id=session.id, turn_index=0)
    # execute_rows=[turn]: the AI reply's turn_index is now recomputed as
    # len(_get_all_turns(...)) right before insert (BUG-01 fix, see
    # conversation_service.py), not the earlier `turn.turn_index + 1` --
    # one existing turn (the learner's own) means the next index is 1,
    # matching this test's own expectation below.
    db = _mock_db(
        get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session},
        execute_rows=[turn],
    )
    provider = _FakeChatProvider(result=AiTurnReply(message="Great choice! Anything to drink?"))

    patches = _patched_pipeline_deps(transcribe_result=_success_transcript())
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider,
    ):
        await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    assert turn.status == SpeakingSubmissionStatus.COMPLETED
    assert turn.content == "I would like to order a pizza please"
    assert turn.transcript_words[0]["word"] == "pizza"

    # The AI turn is the second db.add() call (after the DB commit of the
    # learner turn update, a plain attribute mutation -- no add() needed
    # for that -- so db.add() here is the AI turn being inserted).
    db.add.assert_called_once()
    ai_turn = db.add.call_args.args[0]
    assert isinstance(ai_turn, SpeakingSessionTurn)
    assert ai_turn.role == ChatRole.ASSISTANT
    assert ai_turn.status == SpeakingSubmissionStatus.COMPLETED
    assert ai_turn.content == "Great choice! Anything to drink?"
    assert ai_turn.turn_index == 1


async def test_process_turn_retries_ai_turn_insert_once_on_index_collision() -> None:
    """BUG-01 fix (ROUND6_BUGFIX_REPORT.md) -- reproduced live in production:
    a second turn for the same session, processed concurrently, can take
    the index this AI reply was about to use. The first flush collides
    (IntegrityError on uq_speaking_session_turns_order); process_turn must
    roll back, recompute the index, and retry -- not propagate a 500 and
    not lose the already-generated AI reply."""
    from sqlalchemy.exc import IntegrityError

    session = _make_session()
    turn = _make_turn(session_id=session.id, turn_index=0)
    db = _mock_db(
        get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session},
        execute_rows=[turn],
    )
    db.flush = AsyncMock(
        side_effect=[
            IntegrityError(
                "duplicate key value violates unique constraint "
                '"uq_speaking_session_turns_order"',
                params=None,
                orig=Exception("duplicate key"),
            ),
            None,
        ]
    )
    provider = _FakeChatProvider(result=AiTurnReply(message="Great choice! Anything to drink?"))

    patches = _patched_pipeline_deps(transcribe_result=_success_transcript())
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider,
    ):
        await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    assert turn.status == SpeakingSubmissionStatus.COMPLETED
    assert db.flush.await_count == 2  # first attempt collided, second succeeded
    db.rollback.assert_awaited_once()  # exactly once, for the collided attempt only
    # db.add() is called once per attempt (2 attempts here); the LAST one
    # added is the AI turn that actually made it in (flush succeeded for it).
    ai_turn = db.add.call_args_list[-1].args[0]
    assert isinstance(ai_turn, SpeakingSessionTurn)
    assert ai_turn.status == SpeakingSubmissionStatus.COMPLETED
    assert ai_turn.content == "Great choice! Anything to drink?"


async def test_process_turn_tts_success_sets_ai_audio_path() -> None:
    session = _make_session()
    turn = _make_turn(session_id=session.id, turn_index=0)
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session})
    provider = _FakeChatProvider(result=AiTurnReply(message="Great choice!"))

    patches = _patched_pipeline_deps(transcribe_result=_success_transcript())
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider,
    ), patch(
        "app.services.speaking.conversation_service.get_tts_provider"
    ) as get_tts_mock, patch(
        "app.services.speaking.conversation_service.storage_service.save_bytes",
        return_value="speaking_sessions/s/turn-1-ai.wav",
    ) as save_mock:
        tts_provider = AsyncMock()
        tts_provider.synthesize = AsyncMock(return_value=b"wav-bytes")
        get_tts_mock.return_value = tts_provider
        await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    tts_provider.synthesize.assert_awaited_once_with("Great choice!")
    save_mock.assert_called_once()
    ai_turn = db.add.call_args.args[0]
    assert ai_turn.ai_audio_path == "speaking_sessions/s/turn-1-ai.wav"
    assert ai_turn.status == SpeakingSubmissionStatus.COMPLETED  # TTS success doesn't change this


async def test_process_turn_tts_failure_is_non_fatal_ai_turn_stays_completed() -> None:
    """The central Phase 3 guarantee: a TTS outage must never turn an
    otherwise-successful AI turn into FAILED -- the text reply is still
    valuable without audio."""
    session = _make_session()
    turn = _make_turn(session_id=session.id, turn_index=0)
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session})
    provider = _FakeChatProvider(result=AiTurnReply(message="Great choice!"))

    patches = _patched_pipeline_deps(transcribe_result=_success_transcript())
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider,
    ), patch(
        "app.services.speaking.conversation_service.get_tts_provider"
    ) as get_tts_mock:
        tts_provider = AsyncMock()
        tts_provider.synthesize = AsyncMock(side_effect=RuntimeError("espeak-ng not found"))
        get_tts_mock.return_value = tts_provider
        await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    ai_turn = db.add.call_args.args[0]
    assert ai_turn.status == SpeakingSubmissionStatus.COMPLETED
    assert ai_turn.content == "Great choice!"
    assert ai_turn.ai_audio_path is None


def _two_stage_scenario() -> dict:
    return {
        "ai_role": "Waiter",
        "learner_role": "Customer",
        "scenario_description": "d",
        "learning_objectives": ["o1"],
        "stages": [
            {"name": "Greeting", "goal": "greet", "sample_prompts": []},
            {"name": "Ordering", "goal": "order food", "sample_prompts": []},
        ],
        "opening_utterance": "Hello!",
        "help_strategy": "h",
        "completion_criteria": "c",
    }


async def test_process_turn_advances_stage_when_ai_reports_goal_met() -> None:
    session = _make_session(scenario=_two_stage_scenario(), current_stage_index=0)
    turn = _make_turn(session_id=session.id, turn_index=0)
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session})
    provider = _FakeChatProvider(
        result=AiTurnReply(message="Nice to meet you!", current_stage_goal_met=True)
    )

    patches = _patched_pipeline_deps(transcribe_result=_success_transcript())
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider,
    ):
        await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    assert session.current_stage_index == 1


async def test_process_turn_does_not_advance_stage_when_goal_not_met() -> None:
    session = _make_session(scenario=_two_stage_scenario(), current_stage_index=0)
    turn = _make_turn(session_id=session.id, turn_index=0)
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session})
    provider = _FakeChatProvider(
        result=AiTurnReply(message="What's your name?", current_stage_goal_met=False)
    )

    patches = _patched_pipeline_deps(transcribe_result=_success_transcript())
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider,
    ):
        await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    assert session.current_stage_index == 0


async def test_process_turn_never_advances_past_the_last_stage() -> None:
    session = _make_session(scenario=_two_stage_scenario(), current_stage_index=1)  # already last
    turn = _make_turn(session_id=session.id, turn_index=0)
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session})
    provider = _FakeChatProvider(
        result=AiTurnReply(message="Enjoy your meal!", current_stage_goal_met=True)
    )

    patches = _patched_pipeline_deps(transcribe_result=_success_transcript())
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider,
    ):
        await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    assert session.current_stage_index == 1  # unchanged, no IndexError either


async def test_process_turn_builds_prompt_with_history_and_correct_user_prompt() -> None:
    session = _make_session()
    turn = _make_turn(session_id=session.id, turn_index=2)
    prior_turns = [
        _make_turn(session_id=session.id, turn_index=0, role=ChatRole.ASSISTANT,
                   status=SpeakingSubmissionStatus.COMPLETED, content="Hello! Table for one?"),
        _make_turn(session_id=session.id, turn_index=1, role=ChatRole.USER,
                   status=SpeakingSubmissionStatus.COMPLETED, content="Yes please."),
        turn,
    ]
    db = _mock_db(
        get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session},
        execute_rows=prior_turns,
    )
    provider = _FakeChatProvider(result=AiTurnReply(message="ok"))

    patches = _patched_pipeline_deps(transcribe_result=_success_transcript())
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider,
    ):
        await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    _, kwargs = provider.generate_structured.call_args
    assert kwargs["user_prompt"] == "I would like to order a pizza please"
    assert kwargs["response_model"] is AiTurnReply
    # History composed into the system prompt includes the two prior
    # completed turns (the turn being processed now is not yet COMPLETED
    # in the `execute_rows` snapshot the mock returns, since this is a
    # frozen list set up before process_turn runs its own in-memory update
    # -- this still proves build_turn_system_prompt() received the
    # genuinely prior turns as history).
    assert "Hello! Table for one?" in kwargs["system_prompt"]
    assert "Yes please." in kwargs["system_prompt"]


async def test_process_turn_ollama_failure_keeps_learner_turn_completed_marks_ai_turn_failed() -> None:
    """The central Phase 2 guarantee: a successfully transcribed learner
    turn must NEVER be reverted to FAILED just because the AI's reply
    generation failed afterward -- same "giữ transcript khi lỗi" principle
    already proven for the old single-shot pipeline."""
    session = _make_session()
    turn = _make_turn(session_id=session.id, turn_index=0)
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session})
    provider = _FakeChatProvider(side_effect=RuntimeError("Ollama unreachable"))

    patches = _patched_pipeline_deps(transcribe_result=_success_transcript())
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider,
    ):
        await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    assert turn.status == SpeakingSubmissionStatus.COMPLETED
    assert turn.content == "I would like to order a pizza please"

    ai_turn = db.add.call_args.args[0]
    assert ai_turn.role == ChatRole.ASSISTANT
    assert ai_turn.status == SpeakingSubmissionStatus.FAILED
    # Master 4.1.1 (fix B): the learner-visible text is the fixed generic message; the raw provider text must NOT reach it (it stays in the server log)
    assert ai_turn.processing_error == "Hệ thống chấm điểm AI tạm thời không khả dụng. Vui lòng thử lại sau." and "Ollama unreachable" not in ai_turn.processing_error
    assert ai_turn.content is None


async def test_process_turn_marks_failed_and_still_propagates_on_cancellation_during_transcription() -> None:
    """Same discipline as speaking/pipeline.py's own proven fix: a REAL
    asyncio cancellation (asyncio.wait_for's own timeout, not a mocked
    exception type) during the transcription stage must still mark the
    turn FAILED (never left stuck in "processing" forever) AND propagate
    unchanged -- never swallowed."""
    session = _make_session()
    turn = _make_turn(session_id=session.id)
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session})

    async def _never_completes(*_args, **_kwargs):
        await asyncio.sleep(100)

    with patch(
        "app.services.speaking.conversation_service.storage_service.read_bytes",
        return_value=b"raw-audio",
    ), patch(
        "app.services.speaking.conversation_service.normalize_to_wav", _never_completes
    ):
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(
                conversation_service.process_turn(db, turn_id=turn.id), timeout=0.2
            )

    assert turn.status == SpeakingSubmissionStatus.FAILED
    assert "hủy" in turn.processing_error or "thời gian" in turn.processing_error


async def test_process_turn_marks_ai_turn_failed_and_still_propagates_on_cancellation_during_reply() -> None:
    """Same guarantee for the second stage: cancellation while waiting on
    Ollama's reply must still record a FAILED AI turn (learner turn stays
    COMPLETED) and propagate unchanged."""
    session = _make_session()
    turn = _make_turn(session_id=session.id, turn_index=0)
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session})

    class _NeverCompletesProvider:
        async def generate_structured(self, **_kwargs):
            await asyncio.sleep(100)

    patches = _patched_pipeline_deps(transcribe_result=_success_transcript())
    for p in patches:
        p.start()
    try:
        with patch(
            "app.services.speaking.conversation_service.get_ollama_chat_provider",
            return_value=_NeverCompletesProvider(),
        ):
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(
                    conversation_service.process_turn(db, turn_id=turn.id), timeout=0.2
                )
    finally:
        for p in patches:
            p.stop()

    assert turn.status == SpeakingSubmissionStatus.COMPLETED  # learner turn preserved
    ai_turn = db.add.call_args.args[0]
    assert ai_turn.status == SpeakingSubmissionStatus.FAILED
    assert "hủy" in ai_turn.processing_error or "thời gian" in ai_turn.processing_error


async def test_process_turn_never_references_paid_provider_factories() -> None:
    """Structural guard, same pattern as the 2026-10-28 provider-hardening
    round's tests: the Gemini/OpenAI factories aren't just unused here,
    they are not importable from this module's namespace at all."""
    assert not hasattr(conversation_service, "get_chat_provider")
    assert not hasattr(conversation_service, "get_embedding_provider")


# --- §20 stage-advancement investigation -- root-cause confirmed via live --------
# testing (IMPLEMENTATION_COMPLETION_REPORT.md §20): the turn-processing/stage-
# advancement CODE below was already correct; the actual blocker was that
# `generate_scenario()`'s prompt let stage 0's goal come out as vague
# scene-setting text ("establish the conversation") that has no checkable
# "done" state. These tests pin down the CODE-level guarantees the live
# investigation's 6 cases (A-F) exercised, so this exact class of bug
# (and the separate verbatim-repeat issue found alongside it) has a
# permanent regression test, not just a one-time live observation.


def _last_assistant_turn(**overrides) -> SpeakingSessionTurn:
    defaults = dict(
        role=ChatRole.ASSISTANT, status=SpeakingSubmissionStatus.COMPLETED,
        content="Hello, John Smith! I see you have a reservation. Let me check that for you.",
    )
    defaults.update(overrides)
    return _make_turn(**defaults)


# --- is_verbatim_repeat / _last_assistant_message (pure helper functions) --------


def test_last_assistant_message_returns_most_recent_assistant_content() -> None:
    history = [
        _make_turn(turn_index=0, role=ChatRole.ASSISTANT, content="Hi!"),
        _make_turn(turn_index=1, role=ChatRole.USER, content="Hello"),
        _make_turn(turn_index=2, role=ChatRole.ASSISTANT, content="How can I help?"),
    ]
    assert conversation_service._last_assistant_message(history) == "How can I help?"


def test_last_assistant_message_returns_none_without_any_assistant_turn() -> None:
    history = [_make_turn(turn_index=0, role=ChatRole.USER, content="Hello")]
    assert conversation_service._last_assistant_message(history) is None


def test_is_verbatim_repeat_true_ignoring_case_and_surrounding_whitespace() -> None:
    assert conversation_service.is_verbatim_repeat(
        "  Hello, John Smith!  ", "hello, john smith!"
    )


def test_is_verbatim_repeat_false_for_genuinely_different_text() -> None:
    assert not conversation_service.is_verbatim_repeat("Hello again!", "Hello, John Smith!")


def test_is_verbatim_repeat_false_when_there_is_no_previous_message() -> None:
    assert not conversation_service.is_verbatim_repeat("Hello!", None)


# --- Investigation Case A: clean transcript, stage goal NOT met ------------------
# Transcript: clean ("I would like to order a pizza please").
# Ollama result: current_stage_goal_met=False.
# Expected / actual: current_stage_index stays 0 both before and after;
# learner turn COMPLETED; AI turn COMPLETED. Matches live finding: a
# clean, unambiguous input the model judges as not-yet-sufficient
# correctly leaves the session at the same stage -- no false advance.


async def test_stage_investigation_case_a_clean_transcript_goal_not_met() -> None:
    session = _make_session(scenario=_two_stage_scenario(), current_stage_index=0)
    turn = _make_turn(session_id=session.id, turn_index=0)
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session})
    provider = _FakeChatProvider(
        result=AiTurnReply(message="What's your name?", current_stage_goal_met=False)
    )

    assert session.current_stage_index == 0  # before
    patches = _patched_pipeline_deps(transcribe_result=_success_transcript())
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider,
    ):
        await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    assert session.current_stage_index == 0  # after -- unchanged, as expected
    assert turn.status == SpeakingSubmissionStatus.COMPLETED
    ai_turn = db.add.call_args.args[0]
    assert ai_turn.status == SpeakingSubmissionStatus.COMPLETED


# --- Investigation Case B: clean transcript, stage goal MET ---------------------
# Transcript: clean. Ollama result: current_stage_goal_met=True.
# Expected / actual: current_stage_index goes 0 -> 1, committed via
# `db.commit()`. This is the exact mechanism the live §20 investigation
# proved works correctly once the scenario's goal text is concrete
# (real session 8eda1197-... went 0->1->2 through the real API after the
# scenario-prompt fix -- see §20 for the full live trace).


async def test_stage_investigation_case_b_clean_transcript_goal_met() -> None:
    session = _make_session(scenario=_two_stage_scenario(), current_stage_index=0)
    turn = _make_turn(session_id=session.id, turn_index=0)
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session})
    provider = _FakeChatProvider(
        result=AiTurnReply(message="Nice to meet you!", current_stage_goal_met=True)
    )

    assert session.current_stage_index == 0  # before
    patches = _patched_pipeline_deps(transcribe_result=_success_transcript())
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider,
    ):
        await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    assert session.current_stage_index == 1  # after -- advanced
    db.commit.assert_awaited()


# --- Investigation Case C: noisy-but-understandable transcript ------------------
# Transcript: realistic Vosk noise ("i wud like too ordre a pizzah
# plese" -- garbled spelling, still clearly intelligible intent).
# Expected / actual: the noisy text flows to Ollama completely UNMODIFIED
# (no silent sanitization step eating meaning), and the stage decision
# follows whatever Ollama judged from it -- the CODE does not special-case
# or reject noisy text.


async def test_stage_investigation_case_c_noisy_but_intelligible_transcript() -> None:
    noisy_text = "i wud like too ordre a pizzah plese"
    session = _make_session(scenario=_two_stage_scenario(), current_stage_index=0)
    turn = _make_turn(session_id=session.id, turn_index=0)
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session})
    provider = _FakeChatProvider(
        result=AiTurnReply(message="Sure, one pizza coming up!", current_stage_goal_met=True)
    )

    patches = _patched_pipeline_deps(
        transcribe_result=TranscriptResult(
            text=noisy_text,
            words=[TranscriptWord(word="pizzah", start=0.0, end=0.3, confidence=0.4)],
        )
    )
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider,
    ):
        await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    assert turn.content == noisy_text  # stored verbatim, never "cleaned"
    _, kwargs = provider.generate_structured.call_args
    assert kwargs["user_prompt"] == noisy_text  # sent to Ollama verbatim
    assert session.current_stage_index == 1  # followed Ollama's (correct) judgment


# --- Investigation Case D: Ollama repeats ITS OWN previous turn verbatim --------
# This is the live-observed, 3x-reproduced failure mode (see §20): under
# noisy input, qwen3:8b sometimes echoes its last reply unchanged instead
# of progressing. `process_turn()` now detects an exact (case/whitespace-
# insensitive) repeat against the most recent AI turn in history and
# retries ONCE with an added instruction -- never loops, never fails the
# turn over this.


async def test_stage_investigation_case_d_retries_once_on_verbatim_repeat() -> None:
    session = _make_session(scenario=_two_stage_scenario(), current_stage_index=0)
    turn = _make_turn(session_id=session.id, turn_index=1)
    previous_ai_turn = _last_assistant_turn(session_id=session.id, turn_index=0)
    db = _mock_db(
        get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session},
        execute_rows=[previous_ai_turn, turn],
    )
    repeated_reply = AiTurnReply(
        message=previous_ai_turn.content, current_stage_goal_met=False
    )
    fresh_reply = AiTurnReply(
        message="Thanks! What size pizza would you like?", current_stage_goal_met=True
    )
    provider = _FakeChatProvider(side_effect=[repeated_reply, fresh_reply])

    patches = _patched_pipeline_deps(transcribe_result=_success_transcript())
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider,
    ):
        await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    assert provider.generate_structured.await_count == 2
    ai_turn = db.add.call_args.args[0]
    assert ai_turn.content == "Thanks! What size pizza would you like?"  # the RETRY's result
    assert ai_turn.status == SpeakingSubmissionStatus.COMPLETED
    assert session.current_stage_index == 1  # retry's goal_met=True was honored
    # The retry's own system_prompt carried the nudge -- proves this was
    # genuinely a different call, not a cached/replayed first response.
    second_call_kwargs = provider.generate_structured.await_args_list[1].kwargs
    assert "LƯU Ý QUAN TRỌNG" in second_call_kwargs["system_prompt"]


async def test_stage_investigation_case_d_keeps_original_reply_if_retry_also_repeats() -> None:
    """Never loops past one retry, and never fails the turn just because
    the AI's text happened to repeat twice -- a verbatim repeat is a
    message-quality issue, not a processing failure."""
    session = _make_session(scenario=_two_stage_scenario(), current_stage_index=0)
    turn = _make_turn(session_id=session.id, turn_index=1)
    previous_ai_turn = _last_assistant_turn(session_id=session.id, turn_index=0)
    db = _mock_db(
        get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session},
        execute_rows=[previous_ai_turn, turn],
    )
    repeated_reply = AiTurnReply(message=previous_ai_turn.content, current_stage_goal_met=False)
    provider = _FakeChatProvider(side_effect=[repeated_reply, repeated_reply])

    patches = _patched_pipeline_deps(transcribe_result=_success_transcript())
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider,
    ):
        await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    assert provider.generate_structured.await_count == 2  # exactly one retry, no loop
    ai_turn = db.add.call_args.args[0]
    assert ai_turn.status == SpeakingSubmissionStatus.COMPLETED  # never fails the turn over this
    assert ai_turn.content == previous_ai_turn.content


async def test_stage_investigation_case_d_keeps_original_reply_if_retry_errors() -> None:
    session = _make_session(scenario=_two_stage_scenario(), current_stage_index=0)
    turn = _make_turn(session_id=session.id, turn_index=1)
    previous_ai_turn = _last_assistant_turn(session_id=session.id, turn_index=0)
    db = _mock_db(
        get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session},
        execute_rows=[previous_ai_turn, turn],
    )
    repeated_reply = AiTurnReply(message=previous_ai_turn.content, current_stage_goal_met=False)
    provider = _FakeChatProvider(side_effect=[repeated_reply, OllamaChatError("transient failure")])

    patches = _patched_pipeline_deps(transcribe_result=_success_transcript())
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider,
    ):
        await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    ai_turn = db.add.call_args.args[0]
    assert ai_turn.status == SpeakingSubmissionStatus.COMPLETED  # kept the original reply
    assert ai_turn.content == previous_ai_turn.content
    assert session.current_stage_index == 0  # original reply's goal_met=False honored


async def test_stage_investigation_case_d_does_not_retry_when_reply_is_not_a_repeat() -> None:
    """Sanity check: the retry path must never fire for a normal, non-
    repeated reply -- only exactly one Ollama call for the common case."""
    session = _make_session(scenario=_two_stage_scenario(), current_stage_index=0)
    turn = _make_turn(session_id=session.id, turn_index=1)
    previous_ai_turn = _last_assistant_turn(session_id=session.id, turn_index=0)
    db = _mock_db(
        get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session},
        execute_rows=[previous_ai_turn, turn],
    )
    provider = _FakeChatProvider(
        result=AiTurnReply(
            message="Sure, what would you like to order?", current_stage_goal_met=False
        )
    )

    patches = _patched_pipeline_deps(transcribe_result=_success_transcript())
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider,
    ):
        await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    assert provider.generate_structured.await_count == 1


# --- Investigation Case E: Ollama response does not match the expected schema ---
# `OllamaChatProvider.generate_structured()` itself raises `OllamaChatError`
# when the model's JSON fails Pydantic validation (confirmed by reading
# that provider's own code) -- this never silently defaults
# current_stage_goal_met to True, and never advances the stage on an
# ambiguous/malformed result.


async def test_stage_investigation_case_e_schema_mismatch_never_advances_stage() -> None:
    session = _make_session(scenario=_two_stage_scenario(), current_stage_index=0)
    turn = _make_turn(session_id=session.id, turn_index=0)
    db = _mock_db(get_by_model={"SpeakingSessionTurn": turn, "SpeakingSession": session})
    provider = _FakeChatProvider(
        side_effect=OllamaChatError("Ollama returned JSON that did not match the expected schema")
    )

    patches = _patched_pipeline_deps(transcribe_result=_success_transcript())
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider,
    ):
        await _run_with_patches(patches, conversation_service.process_turn(db, turn_id=turn.id))

    assert session.current_stage_index == 0  # never advanced on an ambiguous result
    assert turn.status == SpeakingSubmissionStatus.COMPLETED  # learner turn still preserved
    ai_turn = db.add.call_args.args[0]
    assert ai_turn.status == SpeakingSubmissionStatus.FAILED
    assert ai_turn.processing_error == "Hệ thống chấm điểm AI tạm thời không khả dụng. Vui lòng thử lại sau." and "schema" not in ai_turn.processing_error   # fix B


# --- Investigation Case F: learner drifts off-topic, then returns to the goal ---
# Two sequential turns on the SAME session: turn 1 is off-topic (goal_met
# correctly False, stage unchanged), turn 2 returns to the objective
# (goal_met True, stage advances) -- the mechanism must handle this drift-
# then-return pattern deterministically across turns, not just in one shot.


async def test_stage_investigation_case_f_off_topic_then_on_topic_advances_on_second_turn() -> None:
    session = _make_session(scenario=_two_stage_scenario(), current_stage_index=0)

    # Turn 1: off-topic.
    turn1 = _make_turn(session_id=session.id, turn_index=0)
    db1 = _mock_db(get_by_model={"SpeakingSessionTurn": turn1, "SpeakingSession": session})
    provider1 = _FakeChatProvider(
        result=AiTurnReply(
            message="That's an interesting question! Anyway, what would you like to order?",
            current_stage_goal_met=False,
        )
    )
    patches1 = _patched_pipeline_deps(
        transcribe_result=TranscriptResult(text="do you like reading books", words=[])
    )
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider1,
    ):
        await _run_with_patches(patches1, conversation_service.process_turn(db1, turn_id=turn1.id))

    assert session.current_stage_index == 0  # unchanged after the off-topic turn

    # Turn 2 (same session): back on-topic.
    turn2 = _make_turn(session_id=session.id, turn_index=2)
    db2 = _mock_db(get_by_model={"SpeakingSessionTurn": turn2, "SpeakingSession": session})
    provider2 = _FakeChatProvider(
        result=AiTurnReply(message="Great choice!", current_stage_goal_met=True)
    )
    patches2 = _patched_pipeline_deps(transcribe_result=_success_transcript())
    with patch(
        "app.services.speaking.conversation_service.get_ollama_chat_provider",
        return_value=provider2,
    ):
        await _run_with_patches(patches2, conversation_service.process_turn(db2, turn_id=turn2.id))

    assert session.current_stage_index == 1  # advanced only once the goal was actually met


# --- Root cause fix: scenario-generation prompt now requires EVERY stage goal ----
# (including stage 0) to be a concrete, checkable milestone -- the actual
# confirmed root cause of "7-8/8 real sessions never advanced past stage 0"
# (see §20): every historical stage-0 goal was vague scene-setting text
# ("establish the conversation...") with no checkable "done" state, while
# later stages' concrete goals worked correctly. This is a content guard,
# not a behavioral test (that requires a real Ollama call -- see §20's
# live trace for the real evidence this fix works end-to-end).


def test_scenario_prompt_requires_concrete_checkable_stage_goals() -> None:
    prompt = conversation_service._SCENARIO_SYSTEM_PROMPT
    assert "CỤ THỂ, CÓ THỂ QUAN SÁT ĐƯỢC" in prompt
    assert "thiết lập bối cảnh" in prompt  # named as a forbidden example
    assert "bắt đầu cuộc trò chuyện" in prompt  # named as a forbidden example
