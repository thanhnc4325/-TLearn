"""AI Speaking Partner — conversation session service
(SPEAKING_AI_IMPLEMENTATION_PLAN.md Phase 1: data model, scenario
generation, and the per-turn context-injection mechanism). Deliberately a
NEW module, separate from `speaking_service.py`/`speaking/pipeline.py` (the
existing single-shot submission flow, untouched by this feature — see the
plan's decision log, item 6/7).

Provider note: `generate_scenario()`/`create_session()` (called directly
from the API route) take an explicit, REQUIRED `chat_provider: ChatProvider`
argument — no default (same pattern as `grading_service.grade_writing()`/
`speaking_evaluation_service.evaluate_speaking()` after the 2026-10-28
provider-hardening round); `api/v1/speaking_sessions.py` always passes
`get_ollama_chat_provider()` explicitly. `process_turn()` (the Phase 2
worker-level orchestrator, run by the arq job) instead calls
`get_ollama_chat_provider()` itself, exactly mirroring `speaking/
pipeline.py::process_speaking_submission()`'s own established pattern
(an orchestrator function constructs the provider via the factory; a
required-argument function it calls receives it explicitly) — not a
default, and not reachable from any other provider.

History-injection design note (plan §1.5/§5.1, decision 2 — resolved to the
SAFE default): `ChatProvider.generate_structured()` has no `messages`/
`history` parameter, and this module deliberately does NOT add one — that
would change a shared interface also used by AI Tutor/Writing, which is
explicitly out of scope for this feature. Instead, `build_turn_system_
prompt()` below composes the scenario + a bounded window of recent turns
into the `system_prompt` TEXT, same technique already proven safe by every
existing `*_SYSTEM_PROMPT_TEMPLATE` in this codebase."""

import asyncio
import logging
import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile

from app.core.config import get_settings
from app.core.rate_limit import check_and_increment_ai_quota
from app.models.enums import ChatRole, CourseLevel, SpeakingSessionStatus, SpeakingSubmissionStatus
from app.models.speaking import SpeakingSession, SpeakingSessionTurn
from app.models.user import User
from app.schemas.speaking import TranscriptWordOut
from app.schemas.speaking_content import PageInfoOut
from app.schemas.speaking_session import (
    AiTurnReply,
    GeneratedScenario,
    SpeakingSessionHistoryItemOut,
    SpeakingSessionHistoryPageOut,
)
from app.services.ai.chat_provider import ChatProvider
from app.services.ai.ollama_chat_provider import get_ollama_chat_provider
from app.services.speaking.session_evaluation_service import (
    NoTurnsToEvaluateError,
    evaluate_session,
)
from app.services.speaking.tts.espeak_provider import get_tts_provider
from app.services.speaking import audio_validation
from app.services.speaking.audio_processing import (
    AudioProcessingError,
    SilentAudioError,
    normalize_to_wav,
    validate_normalized_audio,
)
from app.services.speaking.user_errors import UserFacingError, user_safe_processing_error
from app.services.speaking.vosk_transcription_service import VoskTranscriptionError, transcribe
from app.services.storage_service import storage_service

logger = logging.getLogger("tlearn.speaking_conversation")

# Mirrors speaking_service.py's own allowlist/size-check exactly (kept as a
# separate, small local copy rather than importing that module's private
# `_AUDIO_EXTENSION_ALLOWLIST` constant across modules -- this feature is
# deliberately standalone from the existing submission flow, see the
# module docstring).
_AUDIO_EXTENSION_ALLOWLIST = {"webm", "wav", "ogg"}

# Same provisional, conservative floor as pipeline.py's
# MIN_TRANSCRIPT_WORD_COUNT (kept as a separate constant, not imported --
# this module's turn-processing pipeline is standalone from pipeline.py's
# submission pipeline, even though the reasoning for the value is the same).
MIN_TURN_TRANSCRIPT_WORD_COUNT = 3
from app.services.ai.chat_provider import ChatProvider

# --- Safe-default limits (plan §5.1/§10, decision 3 — resolved to the SAFE
# defaults the task explicitly prioritized: conservative, documented,
# adjustable later; not a schema change, so changing these later needs no
# migration). ---------------------------------------------------------------

# How many of the most recent turns (learner + AI combined) are composed
# into each new turn's system prompt. Older turns are dropped, never
# summarized (a summarization pass would itself be an extra Ollama call per
# turn -- not justified for a v1 feature).
HISTORY_WINDOW_TURNS = 6

# A session is force-ended once this many turns (learner + AI combined)
# exist, regardless of scenario progress -- a hard ceiling against runaway
# sessions, independent of the scenario's own `completion_criteria` (which
# the model evaluates qualitatively, not counted here).
MAX_TURNS_PER_SESSION = 20

# Wall-clock ceiling, checked against `started_at` whenever a new turn
# would be created -- NOT an active timer/scheduled job. A session already
# past this when the learner submits a new turn is force-ended instead of
# processing that turn.
MAX_SESSION_DURATION_MINUTES = 15


_SCENARIO_SYSTEM_PROMPT = """Bạn là một chuyên gia thiết kế giáo trình luyện nói tiếng Anh. \
Hãy thiết kế một tình huống nhập vai (role-play scenario) để một học viên luyện nói tiếng Anh \
với AI, theo đúng chủ đề và trình độ dưới đây.

YÊU CẦU:
(a) Thiết kế 1 vai trò cho AI (ai_role) và 1 vai trò cho học viên (learner_role) phù hợp với chủ đề.
(b) Mô tả ngắn tình huống (scenario_description).
(c) Liệt kê 2-4 mục tiêu luyện tập cụ thể (learning_objectives) — ví dụ mẫu câu/từ vựng/kỹ năng \
cần luyện.
(d) Chia tình huống thành 2-4 giai đoạn (stages) theo trình tự tự nhiên, mỗi giai đoạn có tên \
(name), mục tiêu riêng (goal), và 1-2 câu gợi ý AI có thể dùng để mở đầu giai đoạn đó \
(sample_prompts) — đây là ĐỊNH HƯỚNG, không phải lời thoại cố định. QUAN TRỌNG — goal của MỖI \
giai đoạn (kể cả giai đoạn đầu tiên) PHẢI là một hành động/kết quả CỤ THỂ, CÓ THỂ QUAN SÁT ĐƯỢC \
từ chính nội dung học viên đã nói, để sau này có thể khách quan xác định đã đạt hay chưa đạt \
(ví dụ: "học viên tự giới thiệu tên và nêu rõ mục đích cuộc trò chuyện", "học viên nêu được ít \
nhất 2 chi tiết đặt phòng") — KHÔNG viết goal dạng mơ tả bối cảnh hoặc hành động không có điểm \
kết thúc rõ ràng (ví dụ: "thiết lập bối cảnh", "bắt đầu cuộc trò chuyện", "tạo không khí thân \
thiện" — những cụm này không bao giờ thực sự "xong" nên không thể dùng để đánh giá hoàn thành).
(e) Viết câu AI nói đầu tiên để mở đầu hội thoại (opening_utterance) — đúng vai trò ai_role, \
đúng bối cảnh, bằng tiếng Anh, độ khó phù hợp trình độ {level}.
(f) Mô tả ngắn cách AI nên hỗ trợ khi học viên gặp khó khăn (help_strategy) — ví dụ: gợi ý từ, \
dịch một phần, đơn giản hóa câu hỏi.
(g) Mô tả điều kiện coi là hoàn thành đủ mục tiêu (completion_criteria).

Toàn bộ nội dung AI tạo ra PHẢI bằng tiếng Anh (trừ phần mô tả/mục tiêu có thể song ngữ nếu cần), \
phù hợp với trình độ {level}, và thực tế, tự nhiên — không viết lời thoại cố định cho toàn bộ hội \
thoại, CHỈ thiết kế khung định hướng."""


async def generate_scenario(
    *, topic: str, level: CourseLevel, user_id: str, chat_provider: ChatProvider
) -> GeneratedScenario:
    await check_and_increment_ai_quota(user_id)
    system_prompt = _SCENARIO_SYSTEM_PROMPT.format(level=level.value)
    return await chat_provider.generate_structured(
        system_prompt=system_prompt,
        user_prompt=f"Topic: {topic}\nLevel: {level.value}",
        response_model=GeneratedScenario,
        user_id=user_id,
    )


async def create_session(
    db: AsyncSession,
    *,
    user: User,
    topic: str,
    level: CourseLevel,
    chat_provider: ChatProvider,
) -> tuple[SpeakingSession, list[SpeakingSessionTurn]]:
    """Generates the scenario via Ollama FIRST (in-memory only) and only
    persists a `SpeakingSession` row if that succeeds -- a scenario
    generation failure (Ollama down, invalid response) must never leave a
    half-created, unusable session row behind. Any `OllamaChatError`/
    `OllamaEmbeddingError` raised by `chat_provider` propagates unchanged
    to the caller (the API route maps it to 503, same convention as
    `api/v1/chat.py`).

    Returns `(session, turns)` -- NOT a bare `SpeakingSession` with
    `.turns` already populated. A freshly created session always has
    exactly one turn (the opening line, see below), but it is returned as
    an explicit second value, constructed directly from the local
    `opening_turn` variable -- never by assigning to `session.turns` (the
    relationship), which has `cascade="all, delete-orphan"` and would
    force SQLAlchemy to first lazy-load the EXISTING collection to diff
    against the new value, raising `MissingGreenlet` under the async
    driver outside an awaited context (confirmed via a real, non-mocked
    API call during this feature's own testing -- the same bug class
    already documented elsewhere in this codebase, e.g. `assignment_
    service.get_submission_or_404()`'s comment on eager-loading
    `.result`). This bug was caught once already in this exact function
    (see git history / IMPLEMENTATION_COMPLETION_REPORT.md §17.4) when
    the route forgot this and silently returned an empty turns list --
    fixed by having the route use this tuple instead of re-deriving it."""
    scenario = await generate_scenario(
        topic=topic, level=level, user_id=str(user.id), chat_provider=chat_provider
    )

    now = datetime.now(UTC)
    session = SpeakingSession(
        user_id=user.id,
        topic=topic,
        level=level,
        scenario=scenario.model_dump(mode="json"),
        current_stage_index=0,
        status=SpeakingSessionStatus.ACTIVE,
        started_at=now,
    )
    db.add(session)
    await db.flush()

    # The scenario's opening line is persisted as turn_index=0 (role=
    # assistant) rather than kept as a bare text field on `scenario` only
    # -- this lets it reuse the EXACT same turn/audio infrastructure as
    # every later AI turn (GET .../turns/{id}/audio, `hasAudio`), instead
    # of needing a second, parallel "opening audio" endpoint. TTS failure
    # here is non-fatal for the same reason as process_turn()'s AI turns:
    # the text is still shown even without audio.
    opening_turn = SpeakingSessionTurn(
        session_id=session.id,
        turn_index=0,
        role=ChatRole.ASSISTANT,
        status=SpeakingSubmissionStatus.COMPLETED,
        content=scenario.opening_utterance,
        ai_audio_path=await _try_synthesize_audio(
            session_id=session.id, turn_index=0, text=scenario.opening_utterance
        ),
    )
    db.add(opening_turn)
    await db.commit()
    await db.refresh(session)
    return session, [opening_turn]


async def get_session_or_404(db: AsyncSession, session_id: uuid.UUID) -> SpeakingSession:
    session = await db.get(SpeakingSession, session_id)
    if session is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy phiên luyện nói.")
    return session


def assert_can_view_session(session: SpeakingSession, user: User) -> None:
    """Owner-only -- deliberately no teacher/admin broadening (mirrors
    `speaking_service._assert_can_view_submission()`'s own free-topic case:
    a personal practice session has no course/lesson ownership chain to
    check against at all)."""
    if session.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Bạn không có quyền xem phiên luyện nói này."
        )


async def get_session(
    db: AsyncSession, *, session_id: uuid.UUID, user: User
) -> tuple[SpeakingSession, list[SpeakingSessionTurn]]:
    """Returns `(session, turns)` rather than attaching `turns` to
    `session.turns` -- see `create_session()`'s docstring for why that
    relationship attribute is never assigned to directly anywhere in this
    module (a real `MissingGreenlet` crash, confirmed via a live API
    call)."""
    session = await get_session_or_404(db, session_id)
    assert_can_view_session(session, user)
    turns_result = await db.execute(
        select(SpeakingSessionTurn)
        .where(SpeakingSessionTurn.session_id == session.id)
        .order_by(SpeakingSessionTurn.turn_index)
    )
    turns = list(turns_result.scalars().all())
    return session, turns


async def list_sessions_for_user(
    db: AsyncSession, *, user: User, page: int, page_size: int
) -> SpeakingSessionHistoryPageOut:
    """Own sessions only, regardless of role -- mirrors
    `speaking_service.list_submissions_for_user()`'s own docstring: no
    teacher/admin broadening here (a personal AI Partner practice session
    has no course/lesson ownership chain to check against, same reasoning
    as `assert_can_view_session()` above)."""
    page = max(1, page)
    page_size = max(1, min(page_size, 100))

    total_items = (
        await db.scalar(
            select(func.count(SpeakingSession.id)).where(SpeakingSession.user_id == user.id)
        )
    ) or 0
    rows = (
        (
            await db.execute(
                select(SpeakingSession)
                .where(SpeakingSession.user_id == user.id)
                .order_by(SpeakingSession.started_at.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )

    turn_counts: dict[uuid.UUID, int] = {}
    if rows:
        session_ids = [r.id for r in rows]
        count_rows = await db.execute(
            select(SpeakingSessionTurn.session_id, func.count(SpeakingSessionTurn.id))
            .where(SpeakingSessionTurn.session_id.in_(session_ids))
            .group_by(SpeakingSessionTurn.session_id)
        )
        turn_counts = dict(count_rows.all())

    total_pages = (total_items + page_size - 1) // page_size if total_items else 0
    items = [
        SpeakingSessionHistoryItemOut(
            id=s.id,
            topic=s.topic,
            level=s.level,
            status=s.status,
            started_at=s.started_at,
            ended_at=s.ended_at,
            turn_count=turn_counts.get(s.id, 0),
            overall_score=s.evaluation.get("overall_score") if s.evaluation else None,
            max_score=s.evaluation.get("max_score") if s.evaluation else None,
        )
        for s in rows
    ]
    return SpeakingSessionHistoryPageOut(
        items=items,
        page_info=PageInfoOut(
            page=page, page_size=page_size, total_items=total_items, total_pages=total_pages
        ),
    )


def is_session_expired(session: SpeakingSession, *, now: datetime | None = None) -> bool:
    """Wall-clock check against `MAX_SESSION_DURATION_MINUTES` -- evaluated
    on demand (whenever a new turn is about to be processed), never by a
    background timer/scheduled job (no new infra for this)."""
    now = now or datetime.now(UTC)
    elapsed_minutes = (now - session.started_at).total_seconds() / 60
    return elapsed_minutes >= MAX_SESSION_DURATION_MINUTES


def has_reached_max_turns(turn_count: int) -> bool:
    return turn_count >= MAX_TURNS_PER_SESSION


_TURN_SYSTEM_PROMPT_TEMPLATE = """Bạn đang đóng vai {ai_role} trong một cuộc hội thoại luyện nói \
tiếng Anh với học viên (đóng vai {learner_role}), trình độ {level}.

BỐI CẢNH: {scenario_description}

MỤC TIÊU LUYỆN TẬP CỦA HỌC VIÊN: {objectives}

CÁC GIAI ĐOẠN CỦA HỘI THOẠI (định hướng, không phải script cố định):
{stages_text}

GIAI ĐOẠN HIỆN TẠI (theo đánh giá gần nhất): {current_stage_name} — mục tiêu: {current_stage_goal}

CÁCH HỖ TRỢ KHI HỌC VIÊN GẶP KHÓ KHĂN: {help_strategy}

QUY TẮC BẮT BUỘC:
(a) Luôn trả lời đúng vai {ai_role}, bằng tiếng Anh, độ khó phù hợp trình độ {level}.
(b) Lịch sử hội thoại gần nhất (học viên và bạn) được cung cấp dưới đây — PHẢI phản hồi có mạch \
lạc, nối tiếp đúng ngữ cảnh, KHÔNG lặp lại câu hỏi đã hỏi, KHÔNG bỏ qua điều học viên vừa nói.
(c) Nếu học viên hỏi điều gì đó ngoài kịch bản, hãy trả lời ngắn gọn, hữu ích, rồi tự nhiên quay \
lại mục tiêu luyện tập — KHÔNG từ chối cứng nhắc, KHÔNG lạc đề mãi.
(d) Nếu học viên có vẻ gặp khó khăn (câu trả lời ngắn, lặp lại, hoặc không hiểu), áp dụng cách hỗ \
trợ đã mô tả ở trên.
(e) KHÔNG tự kết thúc hội thoại — chỉ hệ thống hoặc học viên mới kết thúc phiên.
(f) Chỉ trả lời bằng 1 lượt lời thoại duy nhất (những gì {ai_role} nói tiếp theo) — không viết hộ \
lời của học viên, không tóm tắt cả đoạn hội thoại.
(g) Đánh giá riêng (trường current_stage_goal_met): dựa trên TOÀN BỘ lịch sử hội thoại CỘNG lượt \
vừa rồi của học viên, mục tiêu của GIAI ĐOẠN HIỆN TẠI đã thực sự đạt được chưa? Chỉ trả về true khi \
có căn cứ rõ ràng từ nội dung hội thoại (học viên đã thực sự làm được điều mục tiêu yêu cầu) — \
KHÔNG trả về true chỉ vì đã nói đủ số lượt. Nếu còn chưa rõ hoặc chưa đạt, trả về false — việc trả \
false không có hại, hội thoại vẫn tiếp tục bình thường ở giai đoạn hiện tại.

LỊCH SỬ HỘI THOẠI GẦN NHẤT:
{history_text}"""


def build_turn_system_prompt(
    session: SpeakingSession,
    recent_turns: list[SpeakingSessionTurn],
) -> str:
    """Pure function (no DB/network access) -- the Phase 1 deliverable that
    proves Ollama receives the context it needs on every turn: the fixed
    scenario snapshot (role, objectives, stages, help strategy), the
    current stage, and a bounded window of recent turn history composed as
    readable text (see module docstring for why this is text, not a native
    `messages` array). `recent_turns` is expected to already be capped to
    `HISTORY_WINDOW_TURNS` by the caller -- this function does not re-slice
    it, so it stays trivially testable with any list."""
    scenario = session.scenario
    stages = scenario.get("stages", [])
    current_stage = (
        stages[session.current_stage_index]
        if stages and session.current_stage_index < len(stages)
        else {"name": "(không xác định)", "goal": "(không xác định)"}
    )
    stages_text = "\n".join(
        f"{i + 1}. {s['name']} — {s['goal']}" for i, s in enumerate(stages)
    ) or "(không có giai đoạn cụ thể)"
    objectives = "; ".join(scenario.get("learning_objectives", [])) or "(không có mục tiêu cụ thể)"

    if recent_turns:
        history_lines = []
        for turn in recent_turns:
            speaker = "Học viên" if turn.role == ChatRole.USER else scenario.get("ai_role", "AI")
            history_lines.append(f"{speaker}: {turn.content or '(không có nội dung)'}")
        history_text = "\n".join(history_lines)
    else:
        history_text = "(Chưa có lượt nào — đây là lượt đầu tiên của hội thoại.)"

    return _TURN_SYSTEM_PROMPT_TEMPLATE.format(
        ai_role=scenario.get("ai_role", "AI"),
        learner_role=scenario.get("learner_role", "học viên"),
        level=session.level.value,
        scenario_description=scenario.get("scenario_description", ""),
        objectives=objectives,
        stages_text=stages_text,
        current_stage_name=current_stage["name"],
        current_stage_goal=current_stage["goal"],
        help_strategy=scenario.get("help_strategy", ""),
        history_text=history_text,
    )


def recent_turns_window(
    all_turns: list[SpeakingSessionTurn], *, window: int = HISTORY_WINDOW_TURNS
) -> list[SpeakingSessionTurn]:
    """Only COMPLETED turns are ever valid history -- a still-processing or
    failed turn has no reliable `content` to show the model. Takes the
    last `window` of those, oldest first (matches reading order in the
    composed prompt)."""
    completed = [t for t in all_turns if t.status == SpeakingSubmissionStatus.COMPLETED]
    return completed[-window:] if window > 0 else []


def _last_assistant_message(history: list[SpeakingSessionTurn]) -> str | None:
    """The most recent AI turn's own text within `history` (already
    windowed/completed-only), or None if there is no prior AI turn (e.g.
    the very first learner turn, replying only to the opening line which
    IS in history as role=ASSISTANT -- so this only returns None when
    there is truly no assistant turn in the window at all)."""
    for t in reversed(history):
        if t.role == ChatRole.ASSISTANT and t.content:
            return t.content
    return None


def is_verbatim_repeat(message: str, previous_ai_message: str | None) -> bool:
    """Real, reproducible failure mode observed in live testing (see
    IMPLEMENTATION_COMPLETION_REPORT.md §20): under a noisy/ambiguous Vosk
    transcript, `qwen3:8b` sometimes echoes its OWN previous turn's text
    verbatim instead of progressing the conversation. Case/whitespace-
    insensitive exact match only -- deliberately NOT a fuzzy/similarity
    check (no proven-safe threshold for "too similar", and a false
    positive here would discard a legitimately short, naturally repeated
    phrase like "Okay!")."""
    if not previous_ai_message:
        return False
    return message.strip().casefold() == previous_ai_message.strip().casefold()


_REPEAT_AVOIDANCE_NUDGE = """

LƯU Ý QUAN TRỌNG: câu trả lời bạn vừa định đưa ra GIỐNG NGUYÊN VĂN một câu bạn đã nói trước đó \
trong hội thoại này -- đây là lỗi, vì học viên vừa nói thêm nội dung mới mà câu đó không hề phản \
hồi. Lần này PHẢI trả lời khác, phản hồi thực sự dựa trên nội dung MỚI học viên vừa nói ở lượt \
gần nhất, KHÔNG được lặp lại nguyên văn bất kỳ câu nào bạn đã nói trước đó trong hội thoại."""


# --- Phase 3: TTS (shared by the opening turn in create_session() and ---------
# every later AI turn in process_turn()) ------------------------------------


async def _try_synthesize_audio(*, session_id: uuid.UUID, turn_index: int, text: str) -> str | None:
    """Best-effort TTS synthesis -- returns the saved audio's storage path,
    or None if synthesis failed for any reason. NEVER raises: a TTS outage
    must never fail the turn/session creation that calls this (see both
    call sites' own docstrings for why)."""
    try:
        tts_provider = get_tts_provider()
        audio_bytes = await tts_provider.synthesize(text)
        return storage_service.save_bytes(
            f"speaking_sessions/{session_id}", f"turn-{turn_index}-ai.wav", audio_bytes
        )
    except Exception:  # noqa: BLE001 — TTS is best-effort, never fails the caller
        logger.exception(
            "TTS synthesis failed for session %s, turn_index %s -- text is still "
            "saved, audio simply unavailable",
            session_id,
            turn_index,
        )
        return None


# --- Phase 2: the turn loop (audio in -> Vosk -> Ollama reply out) --------------


async def _get_all_turns(db: AsyncSession, session_id: uuid.UUID) -> list[SpeakingSessionTurn]:
    result = await db.execute(
        select(SpeakingSessionTurn)
        .where(SpeakingSessionTurn.session_id == session_id)
        .order_by(SpeakingSessionTurn.turn_index)
    )
    return list(result.scalars().all())


async def _run_evaluation_and_update(
    db: AsyncSession,
    *,
    session: SpeakingSession,
    turns: list[SpeakingSessionTurn],
    chat_provider: ChatProvider,
) -> None:
    """Shared by `end_session()` (automatic, on first end) and
    `retry_evaluation()` (manual retry after a failure). Never raises --
    an evaluation failure must never block ending the session, same
    non-fatal philosophy as Phase 3's TTS. Does NOT commit; the caller
    commits once, after also updating status/end_reason/ended_at (for
    `end_session()`) or alone (for a retry on an already-ended session)."""
    try:
        evaluation = await evaluate_session(
            session=session, turns=turns, chat_provider=chat_provider
        )
        session.evaluation = evaluation.model_dump(mode="json")
        session.evaluation_error = None
    except NoTurnsToEvaluateError:
        # Genuinely nothing to evaluate (e.g. ended right after the
        # opening line, zero learner turns) -- NOT a failure, so
        # `evaluation_error` stays None (the frontend's own distinction:
        # both fields None means "no data", only `evaluation_error` set
        # means "attempted and failed").
        session.evaluation = None
        session.evaluation_error = None
    except Exception as exc:  # noqa: BLE001 — evaluation is best-effort, never blocks ending
        logger.exception("Session evaluation failed for session %s", session.id)
        session.evaluation = None
        session.evaluation_error = str(exc)[:2000]


def _mark_ended(session: SpeakingSession, *, reason: str) -> None:
    """Pure, no I/O -- sets status/end_reason/ended_at only. Deliberately
    separate from evaluation (see `end_session()`/`create_learner_turn()`'s
    auto-end branches): marking a session ended must never require an
    Ollama call, so a learner hitting the turn/duration limit while
    submitting a turn gets a fast, clear rejection, not a request blocked
    on a full session evaluation. A session auto-ended this way has
    `evaluation=None, evaluation_error=None` ("not evaluated yet") until
    something explicitly calls `retry_evaluation()` for it (the frontend
    does this itself once it sees `status=ended` with no evaluation)."""
    if session.status == SpeakingSessionStatus.ENDED:
        return
    session.status = SpeakingSessionStatus.ENDED
    session.end_reason = reason
    session.ended_at = datetime.now(UTC)


async def end_session(
    db: AsyncSession,
    *,
    session: SpeakingSession,
    turns: list[SpeakingSessionTurn],
    reason: str,
    chat_provider: ChatProvider,
) -> SpeakingSession:
    """Idempotent -- ending an already-ended session is a no-op (never
    overwrites the original `end_reason`/`ended_at`/`evaluation`), so a
    learner double-tapping "end session" (or a race with an auto-end from
    the turn-limit check in `create_learner_turn()`) can never corrupt the
    recorded reason or re-run evaluation unexpectedly -- use
    `retry_evaluation()` explicitly for that instead."""
    if session.status == SpeakingSessionStatus.ENDED:
        return session
    _mark_ended(session, reason=reason)
    await _run_evaluation_and_update(db, session=session, turns=turns, chat_provider=chat_provider)
    await db.commit()
    await db.refresh(session)
    return session


async def retry_evaluation(
    db: AsyncSession,
    *,
    session: SpeakingSession,
    turns: list[SpeakingSessionTurn],
    chat_provider: ChatProvider,
) -> SpeakingSession:
    """Phase 5 retry path -- only valid for an already-ended session (an
    active session's evaluation isn't due yet; `end_session()` runs it
    automatically). Re-running is always safe: evaluation is read-only
    over the final transcript, never mutates turns/stage state, so retrying
    after a transient Ollama failure cannot corrupt anything already
    persisted."""
    if session.status != SpeakingSessionStatus.ENDED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Chỉ có thể đánh giá lại một phiên đã kết thúc.",
        )
    await _run_evaluation_and_update(db, session=session, turns=turns, chat_provider=chat_provider)
    await db.commit()
    await db.refresh(session)
    return session


async def create_learner_turn(
    db: AsyncSession,
    *,
    session: SpeakingSession,
    file: UploadFile,
) -> SpeakingSessionTurn:
    """Validates the session is still active and within limits, saves the
    audio, and persists a `processing` learner turn -- mirrors
    `speaking_service.create_submission()`'s validation/save shape for the
    existing single-shot flow, but deliberately not calling into that
    module (standalone, see file docstring). Does NOT enqueue the worker
    job itself -- the caller (API route) does that, after this function
    returns, exactly like `speaking_service.create_submission()`'s own
    caller does."""
    if session.status != SpeakingSessionStatus.ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Phiên luyện nói này đã kết thúc."
        )

    existing_turns = await _get_all_turns(db, session.id)

    if is_session_expired(session):
        _mark_ended(session, reason="max_duration_reached")
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Phiên luyện nói đã đạt giới hạn thời lượng và đã tự động kết thúc.",
        )
    if has_reached_max_turns(len(existing_turns)):
        _mark_ended(session, reason="max_turns_reached")
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Phiên luyện nói đã đạt giới hạn số lượt và đã tự động kết thúc.",
        )

    extension = (file.filename or "").rsplit(".", 1)[-1].lower() if file.filename else ""
    data = await file.read()
    await audio_validation.validate_audio_upload(data, extension=extension, content_type=file.content_type)

    turn_index = len(existing_turns)
    turn = SpeakingSessionTurn(
        session_id=session.id,
        turn_index=turn_index,
        role=ChatRole.USER,
        status=SpeakingSubmissionStatus.PROCESSING,
        audio_file_path="",
    )
    db.add(turn)
    try:
        await db.flush()
    except IntegrityError as exc:
        # Concurrency safety (Phase 4 explicit requirement: "Không để hai
        # lượt đồng thời cập nhật sai trạng thái cùng một phiên"): two
        # requests racing for the same session both compute `turn_index =
        # len(existing_turns)` from their own read, so the second one to
        # reach this flush collides with `uq_speaking_session_turns_order`
        # (session_id, turn_index) -- a real DB-enforced guarantee, not
        # just an application-level check. Rolled back and surfaced as a
        # clear, recoverable 409 (the learner can just submit again) --
        # never a raw 500, and never two turns silently sharing one index.
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Một lượt nói khác của phiên này đang được xử lý. Vui lòng thử lại.",
        ) from exc

    relative_path = storage_service.save_bytes(
        f"speaking_sessions/{session.id}", f"turn-{turn_index}.{extension}", data
    )
    turn.audio_file_path = relative_path
    await db.commit()
    await db.refresh(turn)
    return turn


async def process_turn(db: AsyncSession, *, turn_id: uuid.UUID) -> None:
    """The worker pipeline for ONE learner turn (run by `process_speaking_
    session_turn_task`, one arq job per turn -- decision 4's safe default).
    Mirrors `speaking/pipeline.py`'s try/except-to-FAILED shape: a Vosk/
    audio failure marks THIS turn failed and returns -- it never raises,
    never kills the session (status stays ACTIVE, the learner can submit a
    new turn), satisfying the explicit "không làm mất toàn bộ phiên khi một
    lượt gặp lỗi có thể phục hồi" requirement.

    A SEPARATE try/except wraps the Ollama reply generation: if the
    learner's speech was transcribed successfully but Ollama then fails,
    the learner's turn stays COMPLETED (their transcript is never lost --
    same "giữ transcript khi Ollama lỗi" principle already proven in
    `pipeline.py`) and a new AI turn row is created with status=FAILED, so
    the learner can see exactly which half failed."""
    turn = await db.get(SpeakingSessionTurn, turn_id)
    if turn is None:
        logger.warning("process_turn: turn %s not found", turn_id)
        return
    session = await db.get(SpeakingSession, turn.session_id)
    if session is None:
        logger.warning("process_turn: session %s not found for turn %s", turn.session_id, turn_id)
        return

    # BUG-01 fix (ROUND5_TEST_REPORT.md / ROUND6_BUGFIX_REPORT.md): captured
    # as plain uuid.UUID values, never touched again via the ORM attribute.
    # `session` stays alive across `provider.generate_structured()` below
    # (an Ollama HTTP call, often several seconds) -- when a second turn
    # for the SAME session is processed concurrently in another arq job in
    # this same worker process, re-touching `session.id`/`session.user_id`
    # as a plain attribute access AFTER that gap intermittently triggered
    # an ORM primary-key reload that raised sqlalchemy.exc.MissingGreenlet
    # (confirmed in production: two turns submitted ~400ms apart for one
    # session). A plain Python value has no ORM/connection-pool state at
    # all, so it can never hit this.
    session_id = session.id
    session_user_id = session.user_id

    try:
        original_bytes = storage_service.read_bytes(turn.audio_file_path)
        # BUG-02 fix (ROUND5_TEST_REPORT.md / ROUND6_BUGFIX_REPORT.md): these
        # 3 translate-to-RuntimeError sites no longer interpolate the
        # underlying exception's own message (which could be raw ffmpeg
        # stderr -- library banners, internal /tmp paths, the exact ffmpeg
        # command) into the text that ends up persisted to the learner-
        # facing `turn.processing_error` field below. `from exc` still
        # chains the original, detailed exception, so the outer
        # `logger.exception(...)` a few lines down still logs the full
        # original detail server-side for debugging -- only the user-
        # facing string changes.
        try:
            wav_bytes = await normalize_to_wav(original_bytes)
        except AudioProcessingError as exc:
            raise UserFacingError(
                "Không thể xử lý file âm thanh. Vui lòng kiểm tra định dạng ghi âm và thử lại."
            ) from exc

        try:
            validate_normalized_audio(wav_bytes)
        except SilentAudioError as exc:
            raise UserFacingError(
                "Âm thanh im lặng hoặc không có nội dung, vui lòng nói to hơn và thử lại."
            ) from exc
        except AudioProcessingError as exc:
            raise UserFacingError(
                "Không thể xử lý file âm thanh. Vui lòng thử lại."
            ) from exc

        try:
            transcript = await transcribe(wav_bytes)
        except VoskTranscriptionError as exc:
            raise UserFacingError("Không thể nhận dạng giọng nói, vui lòng thử lại.") from exc

        stripped_text = transcript.text.strip()
        if not stripped_text:
            raise UserFacingError("Không nhận dạng được nội dung nói trong file ghi âm.")
        word_count = len(stripped_text.split())
        if word_count < MIN_TURN_TRANSCRIPT_WORD_COUNT:
            raise UserFacingError(
                f"Nội dung ghi âm quá ngắn (nhận dạng được {word_count} từ, "
                f"cần tối thiểu {MIN_TURN_TRANSCRIPT_WORD_COUNT} từ). Vui lòng nói lại."
            )

        turn.content = transcript.text
        turn.transcript_words = [
            TranscriptWordOut(
                word=w.word, start=w.start, end=w.end, confidence=w.confidence
            ).model_dump(mode="json", by_alias=True)
            for w in transcript.words
        ]
        turn.status = SpeakingSubmissionStatus.COMPLETED
        turn.processing_error = None
        await db.commit()
    except asyncio.CancelledError:
        # Same discipline as speaking/pipeline.py: a real cancellation
        # (arq job_timeout, or a worker shutdown) must still propagate --
        # swallowing it would leave an unresponsive worker slot, worse
        # than a turn stuck in "processing". Best-effort mark FAILED
        # first (so the learner isn't left staring at an eternal spinner)
        # then re-raise unchanged.
        try:
            await db.rollback()
            turn.status = SpeakingSubmissionStatus.FAILED
            turn.processing_error = "Quá trình xử lý bị hủy hoặc vượt quá thời gian cho phép."
            await db.commit()
        except Exception:  # noqa: BLE001 — best-effort only; never mask the cancellation
            logger.exception(
                "process_turn: failed to persist FAILED state after cancellation for turn %s",
                turn_id,
            )
        logger.warning("process_turn cancelled for turn %s", turn_id)
        raise
    except Exception as exc:  # noqa: BLE001 — surfaced to the learner via status polling
        await db.rollback()
        turn.status = SpeakingSubmissionStatus.FAILED
        turn.processing_error = user_safe_processing_error(exc)   # fix B: never the raw exception text
        await db.commit()
        logger.exception("process_turn: transcription stage failed for turn %s", turn_id)
        return

    # Learner turn succeeded -- generate the AI's reply. A failure here is
    # isolated to a separate AI turn row; it never retroactively marks the
    # learner's own (already-committed) turn as failed.
    ai_turn_index = turn.turn_index + 1
    try:
        all_turns = await _get_all_turns(db, session_id)
        history = recent_turns_window(all_turns)
        system_prompt = build_turn_system_prompt(session, history)
        provider = get_ollama_chat_provider()
        reply = await provider.generate_structured(
            system_prompt=system_prompt,
            user_prompt=turn.content,
            response_model=AiTurnReply,
            user_id=str(session_user_id),
        )

        # Repeat-avoidance retry (see IMPLEMENTATION_COMPLETION_REPORT.md
        # §20 for the live evidence this addresses) -- ONE retry only,
        # never a loop, and NEVER fails the turn over this: if the retry
        # itself errors or also repeats, the original reply is kept as-is.
        # A verbatim repeat is a message-quality issue, not something that
        # should ever block the learner's turn from completing.
        if is_verbatim_repeat(reply.message, _last_assistant_message(history)):
            logger.warning(
                "process_turn: AI reply verbatim-repeated a previous turn for session %s "
                "(turn_index=%s) -- retrying once",
                session_id,
                ai_turn_index,
            )
            try:
                reply = await provider.generate_structured(
                    system_prompt=system_prompt + _REPEAT_AVOIDANCE_NUDGE,
                    user_prompt=turn.content,
                    response_model=AiTurnReply,
                    user_id=str(session_user_id),
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — best-effort retry only; keep the original reply
                logger.exception(
                    "process_turn: repeat-avoidance retry failed for session %s, "
                    "keeping the original (repeated) reply",
                    session_id,
                )

        # BUG-01 fix (continued) -- `ai_turn_index` (= the learner turn's
        # own index + 1, computed before the Ollama call above) goes stale
        # if ANOTHER turn for this same session was submitted and
        # processed concurrently in that window: its real next free index
        # may now be higher, and inserting at the stale index collides
        # with a row that concurrent turn already created. Confirmed in
        # production as a genuine IntegrityError on
        # uq_speaking_session_turns_order -- a different symptom from the
        # MissingGreenlet the refresh below guards against, but the same
        # root scenario (two turns of one session processed concurrently).
        # Recomputed fresh right before the insert and retried up to 3
        # times on collision, mirroring create_learner_turn()'s own
        # try/flush/except-IntegrityError handling above for the identical
        # kind of race -- bounded (not an unbounded loop) since the AI
        # reply itself is already generated and expensive to redo.
        for attempt in range(3):
            ai_turn_index = len(await _get_all_turns(db, session_id))
            ai_turn = SpeakingSessionTurn(
                session_id=session_id,
                turn_index=ai_turn_index,
                role=ChatRole.ASSISTANT,
                status=SpeakingSubmissionStatus.COMPLETED,
                content=reply.message,
            )
            db.add(ai_turn)
            try:
                await db.flush()
                break
            except IntegrityError:
                await db.rollback()
                if attempt == 2:
                    raise

        # Explicit, properly-awaited refresh before the first post-Ollama
        # touch of `session.scenario`/`session.current_stage_index` below
        # (see the capture note above `session_id` -- same long-await-
        # then-touch-again risk, but these two can't be replaced by a
        # plain captured value since current_stage_index is mutated and
        # re-committed further down). Also re-syncs `session` after any
        # rollback(s) in the retry loop just above, which unconditionally
        # expire every attribute regardless of `expire_on_commit`.
        await db.refresh(session)

        # Phase 3 (TTS): synthesis failure is deliberately NON-FATAL to the
        # AI turn -- the text reply alone is still valuable to the learner
        # (readable immediately), so a TTS outage must never turn an
        # otherwise-successful turn into FAILED. `ai_audio_path` simply
        # stays None and the frontend shows text-only for this turn (see
        # GET .../turns/{id}/audio's own 404 handling).
        ai_turn.ai_audio_path = await _try_synthesize_audio(
            session_id=session_id, turn_index=ai_turn_index, text=reply.message
        )

        # Phase 4 (adaptive stage navigation): advance to the NEXT stage
        # only when the model itself judged (from the real conversation
        # just exchanged, via `reply.current_stage_goal_met` -- see
        # AiTurnReply's own docstring) that the current stage's goal is
        # satisfied. Never advances past the last stage (bounds-checked),
        # and a session with zero/one stage simply never advances --
        # both are inert no-ops, not errors.
        stages = session.scenario.get("stages", [])
        if (
            reply.current_stage_goal_met
            and stages
            and session.current_stage_index < len(stages) - 1
        ):
            session.current_stage_index += 1

        await db.commit()
    except asyncio.CancelledError:
        # Same discipline as the stage above -- best-effort record a
        # FAILED AI turn (the learner turn itself is already safely
        # COMPLETED and committed), then re-raise unchanged.
        try:
            await db.rollback()
            ai_turn = SpeakingSessionTurn(
                session_id=session_id,
                turn_index=ai_turn_index,
                role=ChatRole.ASSISTANT,
                status=SpeakingSubmissionStatus.FAILED,
                processing_error="Quá trình xử lý bị hủy hoặc vượt quá thời gian cho phép.",
            )
            db.add(ai_turn)
            await db.commit()
        except Exception:  # noqa: BLE001 — best-effort only; never mask the cancellation
            logger.exception(
                "process_turn: failed to persist FAILED AI turn after cancellation for turn %s",
                turn_id,
            )
        logger.warning("process_turn (AI reply stage) cancelled for turn %s", turn_id)
        raise
    except Exception as exc:  # noqa: BLE001 — surfaced to the learner via status polling
        await db.rollback()
        ai_turn = SpeakingSessionTurn(
            session_id=session_id,
            turn_index=ai_turn_index,
            role=ChatRole.ASSISTANT,
            status=SpeakingSubmissionStatus.FAILED,
            processing_error=user_safe_processing_error(exc),   # fix B: provider/network detail stays in the server log
        )
        db.add(ai_turn)
        await db.commit()
        logger.exception("process_turn: AI reply generation failed for turn %s", turn_id)
