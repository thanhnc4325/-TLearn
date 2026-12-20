"""Teacher Training Tasks (DS-3): an Admin creates speaking tasks and assigns them to teachers;
each teacher recording becomes a `training_samples` row with source_type=TEACHER. This source is
fully separate from Student Training Data (different table set, different consent basis: the
teacher's own recording for an assigned task, no student data involved).
"""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDPKMixin, pg_enum
from app.models.enums import TeacherAssignmentStatus, TeacherTaskKind, TeacherTaskStatus, TrainingTaskType

_NOW = text("now()")


class TeacherTrainingTask(UUIDPKMixin, Base):
    __tablename__ = "teacher_training_tasks"
    __table_args__ = (CheckConstraint("required_recordings BETWEEN 1 AND 500", name="ck_teacher_tasks_required"),)

    title: Mapped[str] = mapped_column(String(255), nullable=False)
    instructions: Mapped[str] = mapped_column(Text, nullable=False)
    task_kind: Mapped[TeacherTaskKind] = mapped_column(pg_enum(TeacherTaskKind, "teacher_task_kind"), nullable=False)
    reference_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    difficulty: Mapped[str | None] = mapped_column(String(32), nullable=True)
    training_task_type: Mapped[TrainingTaskType] = mapped_column(
        pg_enum(TrainingTaskType, "training_task_type"), nullable=False
    )
    evaluation_requirements: Mapped[str | None] = mapped_column(Text, nullable=True)
    required_recordings: Mapped[int] = mapped_column(Integer, nullable=False)
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[TeacherTaskStatus] = mapped_column(
        pg_enum(TeacherTaskStatus, "teacher_task_status"), nullable=False, default=TeacherTaskStatus.DRAFT
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW, nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TeacherTrainingAssignment(UUIDPKMixin, Base):
    __tablename__ = "teacher_training_assignments"
    __table_args__ = (
        UniqueConstraint("task_id", "teacher_user_id", name="uq_teacher_assignments"),
        Index("ix_teacher_assignments_teacher", "teacher_user_id"),
    )

    task_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("teacher_training_tasks.id", ondelete="RESTRICT"), nullable=False
    )
    teacher_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    group_label: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[TeacherAssignmentStatus] = mapped_column(
        pg_enum(TeacherAssignmentStatus, "teacher_assignment_status"), nullable=False,
        default=TeacherAssignmentStatus.ASSIGNED,
    )
    assigned_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW, nullable=False)


class TeacherTrainingRecording(UUIDPKMixin, Base):
    """Append-only link between an assignment and the training sample it produced."""

    __tablename__ = "teacher_training_recordings"
    __table_args__ = (UniqueConstraint("assignment_id", "recording_no", name="uq_teacher_recordings_no"),)

    assignment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("teacher_training_assignments.id", ondelete="RESTRICT"), nullable=False
    )
    recording_no: Mapped[int] = mapped_column(Integer, nullable=False)
    sample_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("training_samples.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW, nullable=False)
