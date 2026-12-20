import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPKMixin, pg_enum
from app.models.enums import FeedbackRating, SlideDeckStatus, SlideFileType

if TYPE_CHECKING:
    from app.models.assignment import Assignment
    from app.models.course import Course

EMBEDDING_DIM = 1536  # text-embedding-3-small default dimension (openai_embedding_provider.py)

# Local-embedding storage dimension (mxbai-embed-large via Ollama, confirmed
# via real API calls in the Ollama evaluation phases) — intentionally a
# SEPARATE table (ChunkEmbedding below), never mixed into slide_chunks'
# own vector(1536) column. See Phase 4A/4A.1 design reports.
CHUNK_EMBEDDING_DIM = 1024


class Lesson(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "lessons"

    course_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("courses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    order_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    course: Mapped["Course"] = relationship(back_populates="lessons")
    sections: Mapped[list["LessonSection"]] = relationship(
        back_populates="lesson", cascade="all, delete-orphan", order_by="LessonSection.order_index"
    )
    slide_decks: Mapped[list["SlideDeck"]] = relationship(
        back_populates="lesson",
        cascade="all, delete-orphan",
        order_by="SlideDeck.created_at.desc()",
    )
    assignments: Mapped[list["Assignment"]] = relationship(
        back_populates="lesson", cascade="all, delete-orphan"
    )


class LessonSection(UUIDPKMixin, Base):
    __tablename__ = "lesson_sections"

    lesson_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    start_page: Mapped[int] = mapped_column(Integer, nullable=False)
    end_page: Mapped[int] = mapped_column(Integer, nullable=False)
    order_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    lesson: Mapped["Lesson"] = relationship(back_populates="sections")


class SlideDeck(UUIDPKMixin, TimestampMixin, Base):
    """A lesson may have several decks over time (re-uploads); the most recent
    ``ready`` deck is the active one served to students."""

    __tablename__ = "slide_decks"

    lesson_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False, index=True
    )
    original_file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    file_type: Mapped[SlideFileType] = mapped_column(
        pg_enum(SlideFileType, "slide_file_type"), nullable=False
    )
    status: Mapped[SlideDeckStatus] = mapped_column(
        pg_enum(SlideDeckStatus, "slide_deck_status"),
        nullable=False,
        default=SlideDeckStatus.PROCESSING,
    )
    processing_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    lesson: Mapped["Lesson"] = relationship(back_populates="slide_decks")
    pages: Mapped[list["SlidePage"]] = relationship(
        back_populates="slide_deck", cascade="all, delete-orphan", order_by="SlidePage.page_number"
    )


class SlidePage(UUIDPKMixin, Base):
    __tablename__ = "slide_pages"

    slide_deck_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("slide_decks.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    extracted_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    image_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)

    # Structured content populated by slide_processing.py — read/written as a
    # whole unit, never queried by sub-field (see plan §4 JSONB decision).
    bullet_points: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    key_vocabulary: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    dialogue_example: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    grammar_focus: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    slide_deck: Mapped["SlideDeck"] = relationship(back_populates="pages")
    chunks: Mapped[list["SlideChunk"]] = relationship(
        back_populates="slide_page", cascade="all, delete-orphan"
    )
    teacher_note: Mapped["TeacherNote | None"] = relationship(
        back_populates="slide_page", cascade="all, delete-orphan", uselist=False
    )
    student_notes: Mapped[list["StudentNote"]] = relationship(
        back_populates="slide_page", cascade="all, delete-orphan"
    )
    page_feedback: Mapped[list["SlidePageFeedback"]] = relationship(
        back_populates="slide_page", cascade="all, delete-orphan"
    )


class SlideChunk(UUIDPKMixin, Base):
    __tablename__ = "slide_chunks"

    slide_page_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("slide_pages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Denormalized for fast, index-friendly RAG scoping (plan §3/§10).
    lesson_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chunk_text: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # Nullable (LOCAL-RAG-08C-3): a SlideChunk can exist with no legacy
    # vector yet -- created locally from extracted text/chunking only,
    # before any embedding provider has run. Every retrieval path that
    # reads this column directly (currently only
    # `rag_service.retrieve_relevant_chunks`) MUST filter out NULL rows
    # itself; this column's nullability does not imply any particular
    # query already does so safely.
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM), nullable=True)

    slide_page: Mapped["SlidePage"] = relationship(back_populates="chunks")
    local_embeddings: Mapped[list["ChunkEmbedding"]] = relationship(
        back_populates="chunk", cascade="all, delete-orphan"
    )


class ChunkEmbedding(UUIDPKMixin, Base):
    """Additive, local-embedding storage introduced in Phase 4B — lives
    entirely alongside SlideChunk.embedding (Gemini/OpenAI, vector(1536)),
    never overwriting or reading from it. Not yet used by rag_service.py or
    ingestion_service.py; wiring RAG/ingestion over to this table is a
    separate, explicitly-approved future phase (see the Phase 4A/4A.1/4A.2
    design reports for the full rationale).

    `embedding_version` — not `model_fingerprint` — is the authoritative,
    operator-managed identity for "which embedding generation recipe
    produced this row" (Phase 4A.1): a mutable registry tag like `:latest`
    must never be trusted as an immutable version on its own.
    `model_fingerprint` is kept only as best-effort, nullable audit
    metadata and is deliberately excluded from the unique constraint to
    avoid SQL's NULL-is-not-equal-to-NULL ambiguity."""

    __tablename__ = "chunk_embeddings"
    __table_args__ = (
        UniqueConstraint(
            "chunk_id", "provider", "model", "embedding_version",
            name="uq_chunk_embeddings_chunk_provider_model_version",
        ),
        CheckConstraint(
            f"dimension = {CHUNK_EMBEDDING_DIM}", name="ck_chunk_embeddings_dimension_1024"
        ),
        Index(
            "ix_chunk_embeddings_provider_model_version", "provider", "model", "embedding_version"
        ),
    )

    chunk_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("slide_chunks.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    embedding_version: Mapped[str] = mapped_column(String(64), nullable=False)
    model_fingerprint: Mapped[str | None] = mapped_column(String(128), nullable=True)
    dimension: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(CHUNK_EMBEDDING_DIM), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    chunk: Mapped["SlideChunk"] = relationship(back_populates="local_embeddings")


class TeacherNote(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "teacher_notes"

    slide_page_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("slide_pages.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)

    slide_page: Mapped["SlidePage"] = relationship(back_populates="teacher_note")


class StudentNote(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "student_notes"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    slide_page_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("slide_pages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)

    slide_page: Mapped["SlidePage"] = relationship(back_populates="student_notes")


class SlidePageFeedback(UUIDPKMixin, TimestampMixin, Base):
    """Backs the like/dislike/report ('cờ báo lỗi') controls on the slide
    viewer footer (Requirements §5.3) — one row per (user, slide_page)."""

    __tablename__ = "slide_page_feedback"
    __table_args__ = (
        UniqueConstraint("user_id", "slide_page_id", name="uq_slide_feedback_user_page"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    slide_page_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("slide_pages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    rating: Mapped[FeedbackRating | None] = mapped_column(
        pg_enum(FeedbackRating, "feedback_rating"), nullable=True
    )
    reported: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    slide_page: Mapped["SlidePage"] = relationship(back_populates="page_feedback")


class SlideAnnotation(UUIDPKMixin, TimestampMixin, Base):
    """Round 17: a Student's PERSONAL drawing on one slide page (pen / highlighter stroke or a text note), in the viewer's normalised 0..1 page coordinates.
    Never physically deleted by the application (the runtime role has no DELETE): removal sets `deleted_at`. Only ever read/written WHERE user_id = <caller>.
    Not a student note, not a teacher note, not slide feedback/report, not training data. Table created by migration f4c9a1b3d5e7."""

    __tablename__ = "slide_annotations"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    slide_page_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("slide_pages.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    color: Mapped[str] = mapped_column(String(7), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    points: Mapped[list] = mapped_column(JSONB, nullable=False)
    text: Mapped[str | None] = mapped_column(String(500), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
