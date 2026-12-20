import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPKMixin, pg_enum
from app.models.enums import ChatRole, CourseLevel, SpeakingSessionStatus, SpeakingSubmissionStatus

if TYPE_CHECKING:
    from app.models.speaking_content import (
        SpeakingQuestion,
        SpeakingReferenceSentence,
        SpeakingTopic,
    )


class SpeakingSubmission(UUIDPKMixin, Base):
    """Standalone speaking-practice pipeline (topic-based, no Assignment
    link) — deliberately independent from Assignment/Submission (see the
    approved Speaking design report's open question on Assignments
    integration, not resolved here)."""

    __tablename__ = "speaking_submissions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    lesson_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("lessons.id", ondelete="SET NULL"), nullable=True, index=True
    )
    topic: Mapped[str] = mapped_column(Text, nullable=False)
    audio_file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    status: Mapped[SpeakingSubmissionStatus] = mapped_column(
        pg_enum(SpeakingSubmissionStatus, "speaking_submission_status"),
        nullable=False,
        default=SpeakingSubmissionStatus.PROCESSING,
    )
    processing_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    # Transcript (Vosk) — no independent lifecycle, 1:1 with the submission,
    # so columns here rather than a separate table (same JSONB precedent as
    # SlidePage.bullet_points / GradingResult.rubric_breakdown elsewhere).
    transcript_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    transcript_words: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Evaluation (Gemini) — one JSONB blob holding the whole SpeakingEvaluation
    # shape, same precedent as ChatMessage.sources / GradingResult fields.
    evaluation: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # SpeakUp content-catalog integration — all three nullable, additive,
    # ON DELETE SET NULL (never cascades a content deletion into deleting a
    # student's own attempt history). Every pre-existing free-topic
    # submission has all three as NULL and keeps working unchanged; only a
    # NEW submission that explicitly selects a topic/sentence/question sets
    # these. `topic_id` is independent of `reference_sentence_id`/
    # `reference_question_id` because a topic's "Practice" tab may one day
    # support free-topic-within-a-topic practice with no specific sentence
    # or question selected.
    topic_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("speaking_topics.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    reference_sentence_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("speaking_reference_sentences.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    reference_question_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("speaking_questions.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )

    # Named `practice_topic`, not `topic` — `topic` is already the existing
    # free-text column (line above) holding the student's typed topic
    # string; a relationship of the same name would silently shadow that
    # column's ORM mapping (confirmed via a real autogenerate run, which
    # misread it as "column removed" — caught before any migration/data
    # loss, never applied).
    practice_topic: Mapped["SpeakingTopic | None"] = relationship(foreign_keys=[topic_id])
    reference_sentence: Mapped["SpeakingReferenceSentence | None"] = relationship(
        back_populates="submissions"
    )
    reference_question: Mapped["SpeakingQuestion | None"] = relationship(
        back_populates="submissions"
    )


class SpeakingSession(UUIDPKMixin, TimestampMixin, Base):
    """AI Speaking Partner — a turn-based practice conversation
    (SPEAKING_AI_IMPLEMENTATION_PLAN.md Phase 1). Deliberately a NEW,
    standalone table, independent from `SpeakingSubmission` (the existing
    single-shot "record once, get graded" flow, which this does not
    replace or modify — see the plan's decision log, item 6/7).

    `scenario` is the full AI-generated scenario (role, learner role,
    description, objectives, stages, opening utterance, help strategy,
    completion criteria — see `app/schemas/speaking_session.py`'s
    `GeneratedScenario`) as JSONB, generated ONCE via Ollama when the
    session is created and never regenerated — every turn's system prompt
    is built from this same fixed snapshot plus recent turn history (see
    `conversation_service.build_turn_system_prompt()`), so the scenario
    itself never silently drifts mid-session.

    `current_stage_index` is a plain integer index into
    `scenario["stages"]`, not a stage name string — avoids any risk of the
    model's own stage-name text ever failing to match exactly. Advancing it
    is Phase 4 scope (adaptive scenario); for Phase 1 it stays at 0."""

    __tablename__ = "speaking_sessions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    topic: Mapped[str] = mapped_column(Text, nullable=False)
    level: Mapped[CourseLevel] = mapped_column(
        pg_enum(CourseLevel, "course_level"), nullable=False
    )
    scenario: Mapped[dict] = mapped_column(JSONB, nullable=False)
    current_stage_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[SpeakingSessionStatus] = mapped_column(
        pg_enum(SpeakingSessionStatus, "speaking_session_status"),
        nullable=False,
        default=SpeakingSessionStatus.ACTIVE,
    )
    # Free text, informational only (never branched on in code) — which of
    # "learner ended" / "objectives met" / "turn or duration limit reached"
    # actually ended this session. NULL while status=active.
    end_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Phase 5 (final evaluation) — computed synchronously inside
    # `end_session()` (same "orchestrator calls Ollama directly, like
    # session creation" pattern as Phase 1, not a separate arq job: a
    # whole-session evaluation is a single bounded Ollama call, same cost
    # class as scenario generation). NULL means either "not evaluated yet"
    # (session still active, or ended with zero completed learner turns --
    # nothing to honestly evaluate) or "evaluation attempted and failed"
    # (see `evaluation_error`) -- the two are distinguished by whether
    # `evaluation_error` is set, not by a third status enum: evaluation is
    # synchronous within one request, so there is no "in progress" state
    # to persist between requests.
    evaluation: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    evaluation_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    turns: Mapped[list["SpeakingSessionTurn"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="SpeakingSessionTurn.turn_index",
    )


class SpeakingSessionTurn(UUIDPKMixin, TimestampMixin, Base):
    """One turn within a `SpeakingSession` — either the learner's (role=user,
    `audio_file_path`/`transcript_words` set, `content` holds the Vosk
    transcript) or the AI's (role=assistant, `content` holds the generated
    reply text; `ai_audio_path` is NULL until Phase 3 wires in TTS — the
    column exists now so Phase 3 needs no second migration for this table).

    `status` reuses `SpeakingSubmissionStatus` (processing/completed/failed)
    — exactly the lifecycle a learner turn goes through while its audio is
    being normalized/transcribed/replied-to by the worker (Phase 2). An AI
    turn is created only once its own `content` is already known, so it is
    only ever inserted directly as completed or failed, never left
    `processing` (see pipeline design in conversation_service.py)."""

    __tablename__ = "speaking_session_turns"
    __table_args__ = (
        UniqueConstraint("session_id", "turn_index", name="uq_speaking_session_turns_order"),
    )

    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("speaking_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    turn_index: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[ChatRole] = mapped_column(pg_enum(ChatRole, "chat_role"), nullable=False)
    status: Mapped[SpeakingSubmissionStatus] = mapped_column(
        pg_enum(SpeakingSubmissionStatus, "speaking_submission_status"), nullable=False
    )
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    audio_file_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    ai_audio_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    transcript_words: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    processing_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    session: Mapped["SpeakingSession"] = relationship(back_populates="turns")
