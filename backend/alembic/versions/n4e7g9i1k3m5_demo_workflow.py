"""Controlled demo workflow (2026-12-15): Student -> Vosk -> Qwen3 -> Teacher -> Admin. Separate from every Production training table.

ADDITIVE ONLY: five new tables, three trigger functions. No existing table, row, constraint, consent, score or account is read for a decision, changed or deleted.

  demo_workflow_configs   append-only; the latest row says whether the demo is enabled and names ONE Teacher and ONE Admin by user id. Written by maintenance only
                          (app.db.demo_config, migrator identity): the application role can read it but cannot change who the designated people are.
  demo_submissions        one row per Student speaking submission (PRIMARY KEY = submission id, so a submission can never be routed twice). `guard` enforces the
                          status graph, keeps the AI result snapshot immutable and refuses DELETE.
  demo_teacher_reviews    append-only, label DEMO_TEACHER_REVIEW only (CHECK). Never a gold label, never a two-Teacher consensus.
  demo_admin_decisions    append-only.
  demo_workflow_events    append-only audit; written by a trigger for EVERY status change, so a transition cannot happen without an audit row.

People are stored as plain user ids WITHOUT a foreign key to identity_principals, on purpose: the reviewed account-deletion function fails closed on any unreviewed
foreign key to that table, and this migration must not change how account deletion behaves. The submission FK (RESTRICT) keeps the student's record in place.

Parent: m3d6f8h0j2l4. Downgrade refuses while any demo submission exists (history is never dropped).
"""
from typing import Sequence, Union

from alembic import op

revision: str = "n4e7g9i1k3m5"
down_revision: Union[str, None] = "m3d6f8h0j2l4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STATUSES = (
    "DEMO_SUBMITTED", "AI_PROCESSING", "AI_FAILED", "AI_EVALUATED", "TEACHER_ASSIGNMENT_FAILED", "WAITING_FOR_TEACHER", "TEACHER_REVIEWING", "TEACHER_REVIEW_COMPLETED",
    "ADMIN_ASSIGNMENT_FAILED", "WAITING_FOR_ADMIN", "ADMIN_REVIEWING", "REVISION_REQUESTED", "ADMIN_APPROVED", "ADMIN_REJECTED",
)
# The single definition of the status graph (the service reads nothing else: the database refuses any other step).
TRANSITIONS = (
    ("DEMO_SUBMITTED", "AI_PROCESSING"),
    ("AI_PROCESSING", "AI_EVALUATED"), ("AI_PROCESSING", "AI_FAILED"), ("AI_FAILED", "AI_PROCESSING"),
    ("AI_EVALUATED", "WAITING_FOR_TEACHER"), ("AI_EVALUATED", "TEACHER_ASSIGNMENT_FAILED"), ("TEACHER_ASSIGNMENT_FAILED", "WAITING_FOR_TEACHER"),
    ("WAITING_FOR_TEACHER", "TEACHER_ASSIGNMENT_FAILED"), ("TEACHER_REVIEWING", "TEACHER_ASSIGNMENT_FAILED"),
    ("WAITING_FOR_TEACHER", "TEACHER_REVIEWING"), ("TEACHER_REVIEWING", "TEACHER_REVIEW_COMPLETED"),
    ("TEACHER_REVIEW_COMPLETED", "WAITING_FOR_ADMIN"), ("TEACHER_REVIEW_COMPLETED", "ADMIN_ASSIGNMENT_FAILED"), ("ADMIN_ASSIGNMENT_FAILED", "WAITING_FOR_ADMIN"),
    ("WAITING_FOR_ADMIN", "ADMIN_ASSIGNMENT_FAILED"), ("ADMIN_REVIEWING", "ADMIN_ASSIGNMENT_FAILED"),
    ("WAITING_FOR_ADMIN", "ADMIN_REVIEWING"),
    ("ADMIN_REVIEWING", "ADMIN_APPROVED"), ("ADMIN_REVIEWING", "ADMIN_REJECTED"), ("ADMIN_REVIEWING", "REVISION_REQUESTED"),
    ("REVISION_REQUESTED", "TEACHER_REVIEWING"), ("REVISION_REQUESTED", "TEACHER_ASSIGNMENT_FAILED"),
)
_IN = ", ".join(f"'{s}'" for s in STATUSES)
_EDGES = ", ".join(f"'{a}>{b}'" for a, b in TRANSITIONS)

TABLES = (
    """CREATE TABLE demo_workflow_configs (
  seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  enabled boolean NOT NULL,
  teacher_id uuid,
  admin_id uuid,
  enrol_from timestamptz NOT NULL DEFAULT now(),
  reason text NOT NULL CHECK (length(btrim(reason)) >= 5),
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_demo_config_people CHECK (NOT enabled OR (teacher_id IS NOT NULL AND admin_id IS NOT NULL AND teacher_id <> admin_id))
)""",
    f"""CREATE TABLE demo_submissions (
  submission_id uuid PRIMARY KEY REFERENCES speaking_submissions(id) ON DELETE RESTRICT,
  student_id uuid NOT NULL,
  student_code varchar(24) NOT NULL,
  workflow_label varchar(24) NOT NULL DEFAULT 'DEMO_WORKFLOW' CHECK (workflow_label = 'DEMO_WORKFLOW'),
  status varchar(32) NOT NULL DEFAULT 'DEMO_SUBMITTED' CONSTRAINT ck_demo_submissions_status CHECK (status IN ({_IN})),
  model_option_id varchar(64),
  ai_attempts integer NOT NULL DEFAULT 1 CHECK (ai_attempts >= 1),
  ai_result jsonb,
  ai_model jsonb,
  ai_evaluated_at timestamptz,
  teacher_id uuid,
  teacher_assigned_at timestamptz,
  admin_id uuid,
  admin_assigned_at timestamptz,
  review_round integer NOT NULL DEFAULT 1 CHECK (review_round >= 1),
  failure_code varchar(64),
  failure_message text,
  last_actor_id uuid,
  last_actor_kind varchar(16) NOT NULL DEFAULT 'system' CHECK (last_actor_kind IN ('student', 'teacher', 'admin', 'system')),
  last_note text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
)""",
    "CREATE INDEX ix_demo_submissions_status ON demo_submissions (status, updated_at)",
    "CREATE INDEX ix_demo_submissions_student ON demo_submissions (student_id, created_at)",
    """CREATE TABLE demo_teacher_reviews (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  submission_id uuid NOT NULL REFERENCES demo_submissions(submission_id) ON DELETE RESTRICT,
  review_round integer NOT NULL CHECK (review_round >= 1),
  teacher_id uuid NOT NULL,
  label_type varchar(24) NOT NULL DEFAULT 'DEMO_TEACHER_REVIEW' CHECK (label_type = 'DEMO_TEACHER_REVIEW'),
  content numeric(5,2) NOT NULL CHECK (content BETWEEN 0 AND 40),
  grammar numeric(5,2) NOT NULL CHECK (grammar BETWEEN 0 AND 25),
  vocabulary numeric(5,2) NOT NULL CHECK (vocabulary BETWEEN 0 AND 20),
  fluency numeric(5,2) NOT NULL CHECK (fluency BETWEEN 0 AND 15),
  overall numeric(5,2) GENERATED ALWAYS AS (content + grammar + vocabulary + fluency) STORED,
  labels jsonb NOT NULL CHECK (jsonb_typeof(labels) = 'array' AND jsonb_array_length(labels) >= 1),
  explanation text NOT NULL CHECK (length(btrim(explanation)) >= 10),
  feedback text NOT NULL CHECK (length(btrim(feedback)) >= 10),
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_demo_teacher_reviews_round UNIQUE (submission_id, review_round)
)""",
    """CREATE TABLE demo_admin_decisions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  submission_id uuid NOT NULL REFERENCES demo_submissions(submission_id) ON DELETE RESTRICT,
  review_round integer NOT NULL CHECK (review_round >= 1),
  admin_id uuid NOT NULL,
  decision varchar(20) NOT NULL CHECK (decision IN ('APPROVE', 'REJECT', 'REQUEST_REVISION')),
  explanation text,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_demo_admin_decisions_reason CHECK (decision = 'APPROVE' OR length(btrim(coalesce(explanation, ''))) >= 10),
  CONSTRAINT uq_demo_admin_decisions_round UNIQUE (submission_id, review_round),
  CONSTRAINT fk_demo_admin_decisions_review FOREIGN KEY (submission_id, review_round) REFERENCES demo_teacher_reviews(submission_id, review_round) ON DELETE RESTRICT
)""",
    """CREATE TABLE demo_workflow_events (
  seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  submission_id uuid NOT NULL REFERENCES demo_submissions(submission_id) ON DELETE RESTRICT,
  from_status varchar(32),
  to_status varchar(32) NOT NULL,
  actor_id uuid,
  actor_kind varchar(16) NOT NULL,
  note text,
  failure_code varchar(64),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
)""",
    "CREATE INDEX ix_demo_workflow_events_submission ON demo_workflow_events (submission_id, seq)",
)

FUNCTIONS = (
    """CREATE FUNCTION demo_config_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.enabled THEN
    IF NOT EXISTS (SELECT 1 FROM users WHERE id = NEW.teacher_id AND role::text = 'teacher') THEN RAISE EXCEPTION 'demo_config: the designated Teacher is not an existing teacher account'; END IF;
    IF NOT EXISTS (SELECT 1 FROM users WHERE id = NEW.admin_id AND role::text = 'admin') THEN RAISE EXCEPTION 'demo_config: the designated Admin is not an existing admin account'; END IF;
  END IF;
  RETURN NEW;
END $$""",
    f"""CREATE FUNCTION demo_submission_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'demo_submissions: rows are never deleted'; END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'DEMO_SUBMITTED' OR NEW.ai_result IS NOT NULL OR NEW.teacher_id IS NOT NULL OR NEW.admin_id IS NOT NULL THEN
      RAISE EXCEPTION 'demo_submissions: a row starts as DEMO_SUBMITTED with no result and no assignment'; END IF;
    IF NOT EXISTS (SELECT 1 FROM speaking_submissions s JOIN users u ON u.id = s.user_id WHERE s.id = NEW.submission_id AND s.user_id = NEW.student_id AND u.role::text = 'student') THEN
      RAISE EXCEPTION 'demo_submissions: the submission does not belong to that student'; END IF;
    RETURN NEW;
  END IF;
  IF (NEW.submission_id, NEW.student_id, NEW.student_code, NEW.workflow_label, NEW.created_at) IS DISTINCT FROM (OLD.submission_id, OLD.student_id, OLD.student_code, OLD.workflow_label, OLD.created_at) THEN
    RAISE EXCEPTION 'demo_submissions: identity columns are immutable'; END IF;
  IF OLD.ai_result IS NOT NULL AND (NEW.ai_result, NEW.ai_model, NEW.ai_evaluated_at) IS DISTINCT FROM (OLD.ai_result, OLD.ai_model, OLD.ai_evaluated_at) THEN
    RAISE EXCEPTION 'demo_submissions: the original AI result is immutable'; END IF;
  IF OLD.teacher_id IS NOT NULL AND NEW.teacher_id IS DISTINCT FROM OLD.teacher_id AND OLD.status <> 'TEACHER_ASSIGNMENT_FAILED' THEN
    RAISE EXCEPTION 'demo_submissions: the Teacher may only be reassigned after a failed assignment'; END IF;
  IF OLD.admin_id IS NOT NULL AND NEW.admin_id IS DISTINCT FROM OLD.admin_id AND OLD.status <> 'ADMIN_ASSIGNMENT_FAILED' THEN
    RAISE EXCEPTION 'demo_submissions: the Admin may only be reassigned after a failed assignment'; END IF;
  IF NEW.review_round <> OLD.review_round AND NOT (NEW.review_round = OLD.review_round + 1 AND OLD.status = 'REVISION_REQUESTED') THEN
    RAISE EXCEPTION 'demo_submissions: the review round only advances after a revision request'; END IF;
  IF NEW.status IS DISTINCT FROM OLD.status THEN
    IF (OLD.status || '>' || NEW.status) <> ALL (ARRAY[{_EDGES}]) THEN RAISE EXCEPTION 'demo_submissions: transition % -> % is not allowed', OLD.status, NEW.status; END IF;
    IF NEW.status = 'AI_EVALUATED' AND (NEW.ai_result IS NULL OR NOT EXISTS (SELECT 1 FROM speaking_submissions s WHERE s.id = NEW.submission_id AND s.status::text = 'completed' AND s.evaluation = NEW.ai_result)) THEN
      RAISE EXCEPTION 'demo_submissions: AI_EVALUATED needs the stored result of a completed submission'; END IF;
    IF NEW.status = 'WAITING_FOR_TEACHER' AND NEW.teacher_id IS NULL THEN RAISE EXCEPTION 'demo_submissions: no Teacher assigned'; END IF;
    IF NEW.status = 'WAITING_FOR_ADMIN' AND NEW.admin_id IS NULL THEN RAISE EXCEPTION 'demo_submissions: no Admin assigned'; END IF;
    IF NEW.status = 'TEACHER_REVIEW_COMPLETED' AND NOT EXISTS (SELECT 1 FROM demo_teacher_reviews r WHERE r.submission_id = NEW.submission_id AND r.review_round = NEW.review_round AND r.teacher_id = NEW.teacher_id) THEN
      RAISE EXCEPTION 'demo_submissions: no Teacher review recorded for this round'; END IF;
    IF NEW.status IN ('ADMIN_APPROVED', 'ADMIN_REJECTED', 'REVISION_REQUESTED') AND NOT EXISTS (SELECT 1 FROM demo_admin_decisions d WHERE d.submission_id = NEW.submission_id AND d.review_round = NEW.review_round
         AND d.admin_id = NEW.admin_id AND d.decision = CASE NEW.status WHEN 'ADMIN_APPROVED' THEN 'APPROVE' WHEN 'ADMIN_REJECTED' THEN 'REJECT' ELSE 'REQUEST_REVISION' END) THEN
      RAISE EXCEPTION 'demo_submissions: no matching Admin decision recorded for this round'; END IF;
  END IF;
  NEW.updated_at := clock_timestamp();
  RETURN NEW;
END $$""",
    """CREATE FUNCTION demo_submission_audit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO demo_workflow_events (submission_id, from_status, to_status, actor_id, actor_kind, note, failure_code) VALUES (NEW.submission_id, NULL, NEW.status, NEW.last_actor_id, NEW.last_actor_kind, NEW.last_note, NEW.failure_code);
  ELSIF NEW.status IS DISTINCT FROM OLD.status THEN
    INSERT INTO demo_workflow_events (submission_id, from_status, to_status, actor_id, actor_kind, note, failure_code) VALUES (NEW.submission_id, OLD.status, NEW.status, NEW.last_actor_id, NEW.last_actor_kind, NEW.last_note, NEW.failure_code);
  END IF;
  RETURN NULL;
END $$""",
)

TRIGGERS = (
    "CREATE TRIGGER trg_demo_config_guard BEFORE INSERT ON demo_workflow_configs FOR EACH ROW EXECUTE FUNCTION demo_config_guard()",
    "CREATE TRIGGER trg_demo_submission_guard BEFORE INSERT OR UPDATE OR DELETE ON demo_submissions FOR EACH ROW EXECUTE FUNCTION demo_submission_guard()",
    "CREATE TRIGGER trg_demo_submission_audit AFTER INSERT OR UPDATE ON demo_submissions FOR EACH ROW EXECUTE FUNCTION demo_submission_audit()",
) + tuple(
    f"CREATE TRIGGER trg_{t}_append_only BEFORE UPDATE OR DELETE ON {t} FOR EACH ROW EXECUTE FUNCTION training_append_only()"
    for t in ("demo_workflow_configs", "demo_teacher_reviews", "demo_admin_decisions", "demo_workflow_events")
)

DROP_ORDER = ("demo_workflow_events", "demo_admin_decisions", "demo_teacher_reviews", "demo_submissions", "demo_workflow_configs")


def upgrade() -> None:
    for stmt in TABLES + FUNCTIONS + TRIGGERS:
        op.execute(stmt)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM demo_submissions) THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of n4e7g9i1k3m5: demo workflow history exists. Nothing was changed.';
  END IF;
END $$""")
    for t in DROP_ORDER:
        op.execute(f"DROP TABLE {t}")
    for f in ("demo_submission_audit", "demo_submission_guard", "demo_config_guard"):
        op.execute(f"DROP FUNCTION {f}()")
