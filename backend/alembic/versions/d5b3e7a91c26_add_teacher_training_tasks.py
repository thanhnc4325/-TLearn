"""add teacher training tasks (DS-3): tasks, assignments, recordings.

Revision ID: d5b3e7a91c26
Revises: c4d9a2e6b715
Create Date: 2026-11-09

ADDITIVE ONLY; NOT APPLIED to any database by the author (part of the unapproved chain, CR-11).
Hand-written; rehearsed only on a scratch database. downgrade() drops exactly what is created here.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "d5b3e7a91c26"
down_revision: Union[str, None] = "c4d9a2e6b715"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NEW_ENUMS = {
    "teacher_task_kind": ("word", "sentence", "dialogue", "passage", "pronunciation", "other"),
    "teacher_task_status": ("draft", "published", "closed", "cancelled"),
    "teacher_assignment_status": ("assigned", "withdrawn"),
}
TASK_TYPE = pg.ENUM("asr", "speaking_scoring", "pronunciation", "dialogue_evaluation",
                    name="training_task_type", create_type=False)


def E(name: str) -> pg.ENUM:
    return pg.ENUM(*NEW_ENUMS[name], name=name, create_type=False)


def ts(name: str = "created_at") -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)


def fk(table: str) -> sa.ForeignKey:
    return sa.ForeignKey(f"{table}.id", ondelete="RESTRICT")


TASK_GUARD_FN = """
CREATE OR REPLACE FUNCTION teacher_tasks_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'teacher_training_tasks cannot be deleted (cancel instead)' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'draft' OR NEW.published_at IS NOT NULL THEN
      RAISE EXCEPTION 'a new task must be a draft' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.status IN ('closed', 'cancelled') THEN
    RAISE EXCEPTION 'a % task is final' , OLD.status USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.status <> 'draft' AND (
       NEW.title IS DISTINCT FROM OLD.title OR NEW.instructions IS DISTINCT FROM OLD.instructions
       OR NEW.task_kind IS DISTINCT FROM OLD.task_kind OR NEW.reference_text IS DISTINCT FROM OLD.reference_text
       OR NEW.language IS DISTINCT FROM OLD.language OR NEW.difficulty IS DISTINCT FROM OLD.difficulty
       OR NEW.training_task_type IS DISTINCT FROM OLD.training_task_type
       OR NEW.evaluation_requirements IS DISTINCT FROM OLD.evaluation_requirements
       OR NEW.required_recordings IS DISTINCT FROM OLD.required_recordings
       OR NEW.deadline IS DISTINCT FROM OLD.deadline OR NEW.created_by IS DISTINCT FROM OLD.created_by) THEN
    RAISE EXCEPTION 'the content of a published task is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status THEN
    IF NOT ((OLD.status = 'draft' AND NEW.status IN ('published', 'cancelled'))
         OR (OLD.status = 'published' AND NEW.status IN ('closed', 'cancelled'))) THEN
      RAISE EXCEPTION 'illegal task transition % -> %', OLD.status, NEW.status USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.status = 'published' THEN
      IF NEW.published_at IS NULL THEN
        RAISE EXCEPTION 'publishing must set published_at' USING ERRCODE = 'integrity_constraint_violation';
      END IF;
      IF NOT EXISTS (SELECT 1 FROM teacher_training_assignments WHERE task_id = NEW.id AND status = 'assigned') THEN
        RAISE EXCEPTION 'cannot publish a task with no assigned teacher' USING ERRCODE = 'integrity_constraint_violation';
      END IF;
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

ASSIGNMENT_GUARD_FN = """
CREATE OR REPLACE FUNCTION teacher_assignments_guard() RETURNS trigger AS $$
DECLARE
  tstatus teacher_task_status;
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'assignments cannot be deleted (withdraw instead)' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF TG_OP = 'INSERT' THEN
    SELECT status INTO tstatus FROM teacher_training_tasks WHERE id = NEW.task_id;
    IF tstatus NOT IN ('draft', 'published') THEN
      RAISE EXCEPTION 'cannot assign a % task', tstatus USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF COALESCE((SELECT role::text FROM users WHERE id = NEW.teacher_user_id), '') <> 'teacher' THEN
      RAISE EXCEPTION 'only users with the teacher role can be assigned' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.task_id IS DISTINCT FROM OLD.task_id OR NEW.teacher_user_id IS DISTINCT FROM OLD.teacher_user_id
     OR NEW.assigned_by IS DISTINCT FROM OLD.assigned_by OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'assignment identity is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

RECORDING_GUARD_FN = """
CREATE OR REPLACE FUNCTION teacher_recordings_guard() RETURNS trigger AS $$
DECLARE
  a teacher_training_assignments%ROWTYPE;
  t teacher_training_tasks%ROWTYPE;
  smp training_samples%ROWTYPE;
  n int;
BEGIN
  IF TG_OP <> 'INSERT' THEN
    RAISE EXCEPTION 'teacher_training_recordings is append-only' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT * INTO a FROM teacher_training_assignments WHERE id = NEW.assignment_id;
  SELECT * INTO t FROM teacher_training_tasks WHERE id = a.task_id;
  SELECT * INTO smp FROM training_samples WHERE id = NEW.sample_id;
  IF a.status <> 'assigned' THEN
    RAISE EXCEPTION 'assignment is withdrawn' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF t.status <> 'published' THEN
    RAISE EXCEPTION 'task is not open for recordings (status %)', t.status USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF t.deadline IS NOT NULL AND now() > t.deadline THEN
    RAISE EXCEPTION 'the task deadline has passed' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT count(*) INTO n FROM teacher_training_recordings WHERE assignment_id = NEW.assignment_id;
  IF n >= t.required_recordings THEN
    RAISE EXCEPTION 'the required number of recordings was already submitted' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF smp.source_type <> 'teacher' OR smp.owner_user_id IS DISTINCT FROM a.teacher_user_id
     OR smp.source_record_id <> NEW.id OR smp.task_type <> t.training_task_type THEN
    RAISE EXCEPTION 'the sample must be a TEACHER sample owned by the assigned teacher for this task'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

TRIGGERS = [
    ("trg_teacher_tasks_guard", "teacher_training_tasks", "BEFORE INSERT OR UPDATE OR DELETE", "teacher_tasks_guard"),
    ("trg_teacher_assignments_guard", "teacher_training_assignments", "BEFORE INSERT OR UPDATE OR DELETE", "teacher_assignments_guard"),
    ("trg_teacher_recordings_guard", "teacher_training_recordings", "BEFORE INSERT OR UPDATE OR DELETE", "teacher_recordings_guard"),
]


def upgrade() -> None:
    bind = op.get_bind()
    for name in NEW_ENUMS:
        E(name).create(bind, checkfirst=True)
    op.create_table(
        "teacher_training_tasks",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False),
        sa.Column("task_kind", E("teacher_task_kind"), nullable=False),
        sa.Column("reference_text", sa.Text()),
        sa.Column("language", sa.String(16), nullable=False),
        sa.Column("difficulty", sa.String(32)),
        sa.Column("training_task_type", TASK_TYPE, nullable=False),
        sa.Column("evaluation_requirements", sa.Text()),
        sa.Column("required_recordings", sa.Integer(), nullable=False),
        sa.Column("deadline", sa.DateTime(timezone=True)),
        sa.Column("status", E("teacher_task_status"), nullable=False, server_default="draft"),
        sa.Column("created_by", pg.UUID(as_uuid=True), fk("users"), nullable=False),
        ts(),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("required_recordings BETWEEN 1 AND 500", name="ck_teacher_tasks_required"),
    )
    op.create_table(
        "teacher_training_assignments",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("task_id", pg.UUID(as_uuid=True), fk("teacher_training_tasks"), nullable=False),
        sa.Column("teacher_user_id", pg.UUID(as_uuid=True), fk("users"), nullable=False),
        sa.Column("group_label", sa.String(100)),
        sa.Column("status", E("teacher_assignment_status"), nullable=False, server_default="assigned"),
        sa.Column("assigned_by", pg.UUID(as_uuid=True), fk("users"), nullable=False),
        ts(),
        sa.UniqueConstraint("task_id", "teacher_user_id", name="uq_teacher_assignments"),
    )
    op.create_index("ix_teacher_assignments_teacher", "teacher_training_assignments", ["teacher_user_id"])
    op.create_table(
        "teacher_training_recordings",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("assignment_id", pg.UUID(as_uuid=True), fk("teacher_training_assignments"), nullable=False),
        sa.Column("recording_no", sa.Integer(), nullable=False),
        sa.Column("sample_id", pg.UUID(as_uuid=True), fk("training_samples"), nullable=False, unique=True),
        ts(),
        sa.UniqueConstraint("assignment_id", "recording_no", name="uq_teacher_recordings_no"),
    )
    for fn in (TASK_GUARD_FN, ASSIGNMENT_GUARD_FN, RECORDING_GUARD_FN):
        op.execute(fn)
    for name, table, when, fn in TRIGGERS:
        op.execute(f"CREATE TRIGGER {name} {when} ON {table} FOR EACH ROW EXECUTE FUNCTION {fn}()")


def downgrade() -> None:
    for name, table, _w, _f in reversed(TRIGGERS):
        op.execute(f"DROP TRIGGER IF EXISTS {name} ON {table}")
    for fn in ("teacher_recordings_guard", "teacher_assignments_guard", "teacher_tasks_guard"):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}()")
    op.drop_table("teacher_training_recordings")
    op.drop_table("teacher_training_assignments")
    op.drop_table("teacher_training_tasks")
    bind = op.get_bind()
    for name in reversed(list(NEW_ENUMS)):
        E(name).drop(bind, checkfirst=True)
