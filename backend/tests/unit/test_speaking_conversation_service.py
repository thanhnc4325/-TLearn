"""Unit tests for conversation_service (AI Speaking Partner, Phase 1) —
AsyncSession and ChatProvider are always mocked; no real DB/Ollama/Redis is
used. Covers scenario generation, session create/get/permission, and the
per-turn context-injection prompt builder (the core Phase 1 deliverable)."""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.models.enums import ChatRole, CourseLevel, SpeakingSessionStatus, SpeakingSubmissionStatus
from app.models.speaking import SpeakingSession, SpeakingSessionTurn
from app.models.user import User
from app.schemas.speaking_session import GeneratedScenario, ScenarioStage
from app.services.speaking import conversation_service


def _make_user(**overrides) -> User:
    defaults = dict(
        id=uuid.uuid4(), email="s@example.com", hashed_password="x", full_name="S"
    )
    defaults.update(overrides)
    return User(**defaults)


def _make_scenario(**overrides) -> GeneratedScenario:
    defaults = dict(
        ai_role="Waiter",
        learner_role="Customer",
        scenario_description="Ordering food at a restaurant.",
        learning_objectives=["ask for the menu", "order a dish", "ask for the bill"],
        stages=[
            ScenarioStage(name="Greeting", goal="greet and get seated", sample_prompts=["Hello!"]),
            ScenarioStage(name="Ordering", goal="order food", sample_prompts=["What would you like?"]),
        ],
        opening_utterance="Good evening! Table for one?",
        help_strategy="Offer simpler vocabulary if the learner struggles.",
        completion_criteria="Learner has ordered food and asked for the bill.",
    )
    defaults.update(overrides)
    return GeneratedScenario(**defaults)


class _FakeChatProvider:
    def __init__(self, result) -> None:
        self.generate_structured = AsyncMock(return_value=result)


def _mock_db(*, get_result=None) -> MagicMock:
    db = MagicMock()
    db.add = MagicMock()
    db.flush = AsyncMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()
    db.get = AsyncMock(return_value=get_result)
    execute_result = MagicMock()
    execute_result.scalars.return_value.all.return_value = []
    db.execute = AsyncMock(return_value=execute_result)
    return db


# --- generate_scenario / create_session -----------------------------------------


async def test_generate_scenario_requires_explicit_chat_provider_no_default() -> None:
    with pytest.raises(TypeError, match="chat_provider"):
        await conversation_service.generate_scenario(
            topic="Ordering food", level=CourseLevel.BEGINNER, user_id="user-1"
        )


async def test_generate_scenario_calls_quota_and_returns_provider_result() -> None:
    scenario = _make_scenario()
    provider = _FakeChatProvider(scenario)

    from unittest.mock import patch

    with patch(
        "app.services.speaking.conversation_service.check_and_increment_ai_quota", AsyncMock()
    ) as quota:
        result = await conversation_service.generate_scenario(
            topic="Ordering food", level=CourseLevel.BEGINNER, user_id="user-1", chat_provider=provider
        )

    quota.assert_awaited_once_with("user-1")
    assert result is scenario
    _, kwargs = provider.generate_structured.call_args
    assert kwargs["response_model"] is GeneratedScenario
    assert "Ordering food" in kwargs["user_prompt"]


async def test_create_session_persists_scenario_and_defaults() -> None:
    from unittest.mock import patch

    scenario = _make_scenario()
    provider = _FakeChatProvider(scenario)
    user = _make_user()
    db = _mock_db()

    with patch(
        "app.services.speaking.conversation_service.check_and_increment_ai_quota", AsyncMock()
    ), patch(
        "app.services.speaking.conversation_service._try_synthesize_audio",
        AsyncMock(return_value=None),
    ) as tts_mock:
        session, turns = await conversation_service.create_session(
            db, user=user, topic="Ordering food", level=CourseLevel.BEGINNER, chat_provider=provider
        )

    assert session.user_id == user.id
    assert session.topic == "Ordering food"
    assert session.level == CourseLevel.BEGINNER
    assert session.current_stage_index == 0
    assert session.status == SpeakingSessionStatus.ACTIVE
    assert session.scenario["ai_role"] == "Waiter"
    assert session.scenario["stages"][0]["name"] == "Greeting"

    # 2 db.add() calls: the session row, and the opening turn (turn_index=0,
    # role=assistant, content = the scenario's own opening_utterance) --
    # see create_session()'s own docstring for why the opening line is
    # persisted as a real turn rather than just a text field.
    assert db.add.call_count == 2
    assert turns == [db.add.call_args_list[1].args[0]]
    opening_turn = turns[0]
    assert opening_turn.turn_index == 0
    assert opening_turn.role == ChatRole.ASSISTANT
    assert opening_turn.content == scenario.opening_utterance
    tts_mock.assert_awaited_once_with(
        session_id=session.id, turn_index=0, text=scenario.opening_utterance
    )
    db.commit.assert_awaited_once()


async def test_create_session_never_persists_when_scenario_generation_fails() -> None:
    """A provider failure must propagate without ever calling db.add()/
    db.commit() -- no half-created session row left behind."""
    from unittest.mock import patch

    provider = _FakeChatProvider(None)
    provider.generate_structured = AsyncMock(side_effect=RuntimeError("Ollama unreachable"))
    user = _make_user()
    db = _mock_db()

    with patch("app.services.speaking.conversation_service.check_and_increment_ai_quota", AsyncMock()):
        with pytest.raises(RuntimeError, match="Ollama unreachable"):
            await conversation_service.create_session(
                db, user=user, topic="t", level=CourseLevel.BEGINNER, chat_provider=provider
            )

    db.add.assert_not_called()
    db.commit.assert_not_awaited()


# --- permission -------------------------------------------------------------------


def test_assert_can_view_session_allows_owner() -> None:
    user = _make_user()
    session = SpeakingSession(
        id=uuid.uuid4(), user_id=user.id, topic="t", level=CourseLevel.BEGINNER,
        scenario={}, current_stage_index=0, status=SpeakingSessionStatus.ACTIVE,
        started_at=datetime.now(UTC),
    )
    conversation_service.assert_can_view_session(session, user)  # must not raise


def test_assert_can_view_session_rejects_non_owner() -> None:
    owner = _make_user()
    other = _make_user(id=uuid.uuid4(), email="other@example.com")
    session = SpeakingSession(
        id=uuid.uuid4(), user_id=owner.id, topic="t", level=CourseLevel.BEGINNER,
        scenario={}, current_stage_index=0, status=SpeakingSessionStatus.ACTIVE,
        started_at=datetime.now(UTC),
    )
    with pytest.raises(HTTPException) as exc_info:
        conversation_service.assert_can_view_session(session, other)
    assert exc_info.value.status_code == 403


async def test_get_session_or_404_raises_for_missing_session() -> None:
    db = _mock_db(get_result=None)
    with pytest.raises(HTTPException) as exc_info:
        await conversation_service.get_session_or_404(db, uuid.uuid4())
    assert exc_info.value.status_code == 404


async def test_get_session_rejects_non_owner() -> None:
    owner = _make_user()
    other = _make_user(id=uuid.uuid4(), email="other@example.com")
    session = SpeakingSession(
        id=uuid.uuid4(), user_id=owner.id, topic="t", level=CourseLevel.BEGINNER,
        scenario={}, current_stage_index=0, status=SpeakingSessionStatus.ACTIVE,
        started_at=datetime.now(UTC),
    )
    db = _mock_db(get_result=session)
    with pytest.raises(HTTPException) as exc_info:
        await conversation_service.get_session(db, session_id=session.id, user=other)
    assert exc_info.value.status_code == 403


async def test_get_session_loads_turns_ordered() -> None:
    owner = _make_user()
    session = SpeakingSession(
        id=uuid.uuid4(), user_id=owner.id, topic="t", level=CourseLevel.BEGINNER,
        scenario={}, current_stage_index=0, status=SpeakingSessionStatus.ACTIVE,
        started_at=datetime.now(UTC),
    )
    turn = SpeakingSessionTurn(
        id=uuid.uuid4(), session_id=session.id, turn_index=0, role=ChatRole.USER,
        status=SpeakingSubmissionStatus.COMPLETED, content="hello",
    )
    db = _mock_db(get_result=session)
    db.execute.return_value.scalars.return_value.all.return_value = [turn]

    result_session, result_turns = await conversation_service.get_session(
        db, session_id=session.id, user=owner
    )

    assert result_session is session
    assert result_turns == [turn]


# --- list_sessions_for_user: history, own-only, pagination ------------------


def _mock_db_for_session_list(*, total: int, rows: list, turn_counts: list[tuple]) -> MagicMock:
    db = MagicMock()
    db.scalar = AsyncMock(return_value=total)

    rows_scalars_result = MagicMock()
    rows_scalars_result.all = MagicMock(return_value=rows)
    rows_execute_result = MagicMock()
    rows_execute_result.scalars = MagicMock(return_value=rows_scalars_result)

    counts_execute_result = MagicMock()
    counts_execute_result.all = MagicMock(return_value=turn_counts)

    # First execute() call = the paginated session rows; second = the
    # per-session turn-count group-by (only issued when rows is non-empty,
    # see list_sessions_for_user's own `if rows:` guard).
    db.execute = AsyncMock(side_effect=[rows_execute_result, counts_execute_result])
    return db


async def test_list_sessions_for_user_maps_rows_turn_counts_and_evaluation() -> None:
    owner = _make_user()
    s1 = SpeakingSession(
        id=uuid.uuid4(), user_id=owner.id, topic="Ordering food", level=CourseLevel.BEGINNER,
        scenario={}, current_stage_index=1, status=SpeakingSessionStatus.ENDED,
        started_at=datetime.now(UTC), ended_at=datetime.now(UTC),
        evaluation={"overall_score": 72.0, "max_score": 100.0},
    )
    s2 = SpeakingSession(
        id=uuid.uuid4(), user_id=owner.id, topic="Asking directions", level=CourseLevel.BEGINNER,
        scenario={}, current_stage_index=0, status=SpeakingSessionStatus.ACTIVE,
        started_at=datetime.now(UTC), ended_at=None, evaluation=None,
    )
    db = _mock_db_for_session_list(
        total=2, rows=[s1, s2], turn_counts=[(s1.id, 4), (s2.id, 1)]
    )

    result = await conversation_service.list_sessions_for_user(
        db, user=owner, page=1, page_size=20
    )

    assert result.page_info.total_items == 2
    assert len(result.items) == 2
    assert result.items[0].id == s1.id
    assert result.items[0].turn_count == 4
    assert result.items[0].overall_score == 72.0
    assert result.items[0].max_score == 100.0
    assert result.items[1].id == s2.id
    assert result.items[1].turn_count == 1
    assert result.items[1].overall_score is None


async def test_list_sessions_for_user_clamps_page_size() -> None:
    owner = _make_user()
    db = _mock_db_for_session_list(total=0, rows=[], turn_counts=[])

    result = await conversation_service.list_sessions_for_user(
        db, user=owner, page=0, page_size=9999
    )

    assert result.page_info.page == 1  # clamped up from 0
    assert result.page_info.page_size == 100  # clamped down from 9999
    assert result.items == []


# --- limits (pure functions) -------------------------------------------------------


def test_is_session_expired_false_when_within_duration() -> None:
    session = SpeakingSession(
        id=uuid.uuid4(), user_id=uuid.uuid4(), topic="t", level=CourseLevel.BEGINNER,
        scenario={}, current_stage_index=0, status=SpeakingSessionStatus.ACTIVE,
        started_at=datetime.now(UTC) - timedelta(minutes=5),
    )
    assert conversation_service.is_session_expired(session) is False


def test_is_session_expired_true_when_past_max_duration() -> None:
    session = SpeakingSession(
        id=uuid.uuid4(), user_id=uuid.uuid4(), topic="t", level=CourseLevel.BEGINNER,
        scenario={}, current_stage_index=0, status=SpeakingSessionStatus.ACTIVE,
        started_at=datetime.now(UTC)
        - timedelta(minutes=conversation_service.MAX_SESSION_DURATION_MINUTES + 1),
    )
    assert conversation_service.is_session_expired(session) is True


def test_has_reached_max_turns() -> None:
    assert conversation_service.has_reached_max_turns(conversation_service.MAX_TURNS_PER_SESSION) is True
    assert conversation_service.has_reached_max_turns(conversation_service.MAX_TURNS_PER_SESSION - 1) is False


# --- recent_turns_window -----------------------------------------------------------


def _turn(*, index: int, role: ChatRole, status: SpeakingSubmissionStatus, content: str) -> SpeakingSessionTurn:
    return SpeakingSessionTurn(
        id=uuid.uuid4(), session_id=uuid.uuid4(), turn_index=index, role=role,
        status=status, content=content,
    )


def test_recent_turns_window_filters_non_completed() -> None:
    turns = [
        _turn(index=0, role=ChatRole.USER, status=SpeakingSubmissionStatus.COMPLETED, content="a"),
        _turn(index=1, role=ChatRole.ASSISTANT, status=SpeakingSubmissionStatus.FAILED, content="b"),
        _turn(index=2, role=ChatRole.USER, status=SpeakingSubmissionStatus.PROCESSING, content="c"),
    ]
    result = conversation_service.recent_turns_window(turns)
    assert result == [turns[0]]


def test_recent_turns_window_respects_window_size() -> None:
    turns = [
        _turn(index=i, role=ChatRole.USER, status=SpeakingSubmissionStatus.COMPLETED, content=str(i))
        for i in range(10)
    ]
    result = conversation_service.recent_turns_window(turns, window=3)
    assert [t.content for t in result] == ["7", "8", "9"]


# --- build_turn_system_prompt (core Phase 1 deliverable) --------------------------


def _session_with_scenario(**scenario_overrides) -> SpeakingSession:
    scenario = _make_scenario(**scenario_overrides).model_dump(mode="json")
    return SpeakingSession(
        id=uuid.uuid4(), user_id=uuid.uuid4(), topic="t", level=CourseLevel.BEGINNER,
        scenario=scenario, current_stage_index=0, status=SpeakingSessionStatus.ACTIVE,
        started_at=datetime.now(UTC),
    )


def test_build_turn_system_prompt_includes_scenario_fields() -> None:
    session = _session_with_scenario()
    prompt = conversation_service.build_turn_system_prompt(session, [])

    assert "Waiter" in prompt
    assert "Customer" in prompt
    assert "Ordering food at a restaurant." in prompt
    assert "ask for the menu" in prompt
    assert "Offer simpler vocabulary" in prompt
    assert "Greeting" in prompt and "Ordering" in prompt  # both stages listed


def test_build_turn_system_prompt_reflects_current_stage_index() -> None:
    session = _session_with_scenario()
    session.current_stage_index = 1
    prompt = conversation_service.build_turn_system_prompt(session, [])
    assert "GIAI ĐOẠN HIỆN TẠI" in prompt
    assert "order food" in prompt  # stage[1].goal


def test_build_turn_system_prompt_empty_history_says_first_turn() -> None:
    session = _session_with_scenario()
    prompt = conversation_service.build_turn_system_prompt(session, [])
    assert "lượt đầu tiên" in prompt


def test_build_turn_system_prompt_includes_recent_turn_content_in_order() -> None:
    session = _session_with_scenario()
    turns = [
        _turn(index=0, role=ChatRole.ASSISTANT, status=SpeakingSubmissionStatus.COMPLETED,
              content="Good evening! Table for one?"),
        _turn(index=1, role=ChatRole.USER, status=SpeakingSubmissionStatus.COMPLETED,
              content="Yes please, just me."),
    ]
    prompt = conversation_service.build_turn_system_prompt(session, turns)

    ai_pos = prompt.index("Good evening! Table for one?")
    learner_pos = prompt.index("Yes please, just me.")
    assert ai_pos < learner_pos  # chronological order preserved
    assert "Waiter: Good evening!" in prompt  # AI turn labeled by ai_role
    assert "Học viên: Yes please" in prompt  # learner turn labeled "Học viên"


def test_build_turn_system_prompt_handles_missing_stages_gracefully() -> None:
    session = _session_with_scenario(stages=[])
    prompt = conversation_service.build_turn_system_prompt(session, [])
    assert "không có giai đoạn cụ thể" in prompt
    assert "(không xác định)" in prompt
