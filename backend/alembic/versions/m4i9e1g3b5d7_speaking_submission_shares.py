"""Student-controlled sharing of a free-topic speaking submission with one teacher (production program, migration M5). NOT APPLIED ANYWHERE.

Owner decision O-10: course enrolment is NOT consent to expose a student's private free-practice audio. A teacher may re-score a free-topic
(lesson-less) submission only while an ACTIVE share row exists: created by the submission's owner, for exactly that submission and that teacher,
not revoked, not expired. Parent: l3h8d0f2a4c6 (unapplied). Design only; execution needs separate approval per environment.

Table speaking_submission_shares(id, submission_id, student_id, teacher_id, created_at, expires_at NOT NULL, revoked_at):
  * expires_at is mandatory (a share never lasts forever) and must be after created_at;
  * identity columns are frozen by trigger; the only permitted UPDATE is revoked_at NULL -> timestamp (idempotent revoke keeps the first value);
  * INSERT guard: student_id must own the submission, the submission must have no lesson (course-bound audio is governed by course ownership),
    teacher_id must be an ACTIVE teacher, and student_id <> teacher_id;
  * at most one non-revoked share per (submission, teacher) via a partial unique index (re-sharing after revoke creates a new row = audit history);
  * rows are never deleted (DELETE is not granted by the privilege policy and the trigger refuses it).
Privilege policy: the table must be classified in backend/db_roles/30_privilege_policy.sql ('mutable') when this revision is approved; the script fails closed otherwise.
Downgrade refuses while any share row exists.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "m4i9e1g3b5d7"
down_revision: Union[str, None] = "l3h8d0f2a4c6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

T = "speaking_submission_shares"

CREATE_TABLE = f"""
CREATE TABLE {T} (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  submission_id uuid NOT NULL REFERENCES speaking_submissions(id) ON DELETE RESTRICT,
  student_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  teacher_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  revoked_at timestamptz,
  CONSTRAINT ck_speaking_submission_shares_expiry CHECK (expires_at > created_at),
  CONSTRAINT ck_speaking_submission_shares_distinct CHECK (student_id <> teacher_id),
  CONSTRAINT ck_speaking_submission_shares_revoked CHECK (revoked_at IS NULL OR revoked_at >= created_at)
)"""
INDEXES = [
    f"CREATE UNIQUE INDEX uq_speaking_submission_shares_open ON {T} (submission_id, teacher_id) WHERE revoked_at IS NULL",
    f"CREATE INDEX ix_speaking_submission_shares_teacher ON {T} (teacher_id, expires_at)",
    f"CREATE INDEX ix_speaking_submission_shares_student ON {T} (student_id, created_at DESC)",
]
GUARD_FN = """
CREATE OR REPLACE FUNCTION speaking_submission_shares_guard() RETURNS trigger AS $$
DECLARE owner_id uuid; lesson uuid; t_role text; t_active boolean;
BEGIN
  IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'speaking_submission_shares rows are never deleted'; END IF;
  IF TG_OP = 'INSERT' THEN
    SELECT user_id, lesson_id INTO owner_id, lesson FROM speaking_submissions WHERE id = NEW.submission_id;
    IF owner_id IS NULL OR owner_id <> NEW.student_id THEN RAISE EXCEPTION 'only the owner of the submission can share it'; END IF;
    IF lesson IS NOT NULL THEN RAISE EXCEPTION 'course-bound submissions are not shared through this table'; END IF;
    SELECT role::text, is_active INTO t_role, t_active FROM users WHERE id = NEW.teacher_id;
    IF t_role IS DISTINCT FROM 'teacher' OR t_active IS NOT TRUE THEN RAISE EXCEPTION 'a share target must be an active teacher'; END IF;
    IF NEW.revoked_at IS NOT NULL THEN RAISE EXCEPTION 'a share cannot be created already revoked'; END IF;
    RETURN NEW;
  END IF;
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.submission_id IS DISTINCT FROM OLD.submission_id OR NEW.student_id IS DISTINCT FROM OLD.student_id
     OR NEW.teacher_id IS DISTINCT FROM OLD.teacher_id OR NEW.created_at IS DISTINCT FROM OLD.created_at OR NEW.expires_at IS DISTINCT FROM OLD.expires_at THEN
    RAISE EXCEPTION 'share identity and expiry are immutable; revoke and create a new share instead';
  END IF;
  IF OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at THEN RAISE EXCEPTION 'a revoked share stays revoked'; END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql"""
TRIGGER = f"CREATE TRIGGER speaking_submission_shares_guard BEFORE INSERT OR UPDATE OR DELETE ON {T} FOR EACH ROW EXECUTE FUNCTION speaking_submission_shares_guard()"
DOWNGRADE_CHECK = f"""
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM {T}) THEN RAISE EXCEPTION 'downgrade refused: {T} holds share/consent history'; END IF;
END $$"""


def upgrade() -> None:
    op.execute(CREATE_TABLE)
    for stmt in INDEXES:
        op.execute(stmt)
    op.execute(GUARD_FN)
    op.execute(TRIGGER)


def downgrade() -> None:
    op.execute(f"LOCK TABLE {T} IN ACCESS EXCLUSIVE MODE")
    op.execute(DOWNGRADE_CHECK)
    op.execute(f"DROP TRIGGER speaking_submission_shares_guard ON {T}")
    op.execute("DROP FUNCTION speaking_submission_shares_guard()")
    op.execute(f"DROP TABLE {T}")
