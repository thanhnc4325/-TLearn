import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPKMixin, pg_enum
from app.models.enums import AssignmentType, SubmissionStatus

if TYPE_CHECKING:
    from app.models.lesson import Lesson


class Assignment(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "assignments"

    lesson_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False, index=True
    )
    type: Mapped[AssignmentType] = mapped_column(
        pg_enum(AssignmentType, "assignment_type"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    instructions: Mapped[str] = mapped_column(Text, nullable=False, default="")
    max_score: Mapped[float] = mapped_column(Float, nullable=False, default=100)
    word_count_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    time_limit_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quiz_questions: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    due_notice: Mapped[str | None] = mapped_column(String(255), nullable=True)

    lesson: Mapped["Lesson"] = relationship(back_populates="assignments")
    submissions: Mapped[list["Submission"]] = relationship(
        back_populates="assignment", cascade="all, delete-orphan"
    )


class Submission(UUIDPKMixin, Base):
    __tablename__ = "submissions"

    assignment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("assignments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    type: Mapped[AssignmentType] = mapped_column(
        pg_enum(AssignmentType, "assignment_type"), nullable=False
    )
    content_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    audio_file_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    quiz_answers: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[SubmissionStatus] = mapped_column(
        pg_enum(SubmissionStatus, "submission_status"),
        nullable=False,
        default=SubmissionStatus.PENDING,
    )

    assignment: Mapped["Assignment"] = relationship(back_populates="submissions")
    result: Mapped["GradingResult | None"] = relationship(
        back_populates="submission", cascade="all, delete-orphan", uselist=False
    )


class GradingResult(UUIDPKMixin, Base):
    __tablename__ = "grading_results"

    submission_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("submissions.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    overall_score: Mapped[float] = mapped_column(Float, nullable=False)
    max_score: Mapped[float] = mapped_column(Float, nullable=False)
    summary_feedback: Mapped[str] = mapped_column(Text, nullable=False, default="")
    rubric_breakdown: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    error_annotations: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    strengths: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    areas_for_improvement: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    teacher_override_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    teacher_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    graded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    submission: Mapped["Submission"] = relationship(back_populates="result")
