"""One Speaking workflow (2026-12-16): the separate demo tables become THE review stage of a Student speaking submission. Nothing is created beside them.

RENAMED in place (every row, key and timestamp is kept; the append-only tables are not rewritten):
  demo_workflow_configs -> speaking_review_routing        which Teacher and which Admin receive the submissions
  demo_submissions      -> speaking_reviews               one row per submission: the official workflow state
  demo_teacher_reviews  -> speaking_review_assessments    the Teacher's own scores and labels
  demo_admin_decisions  -> speaking_review_decisions
  demo_workflow_events  -> speaking_review_events         the audit trail

ONE AI SCORE: speaking_submissions.evaluation is the only result that is read or written. speaking_reviews no longer receives a copy (the database refuses one); a copy made under the demo stays
as history after the migration has PROVED that it equals its original (it stops otherwise). From now on the database also refuses to change that original once the submission is in review.
ONE STUDENT REFERENCE: no pseudonym is stored any more; every screen uses the reference of the Training Data module.

GOLD-LABEL PROTECTION (new): the Teacher of a Speaking review sees the AI score, so that Teacher can never record an `independent` (blind) revision of a training sample of the same recording.

A row made under the demo keeps its marks ('DEMO_WORKFLOW', 'DEMO_TEACHER_REVIEW'); new rows are 'SPEAKING_REVIEW' / 'SINGLE_TEACHER_REVIEW'. Neither is ever a gold label.
No consent, account, score, training sample, dataset or flag is read for a decision, changed or deleted.

Parent: n4e7g9i1k3m5. No column or row is dropped. Downgrade restores the previous names and rules; it refuses while any review made after this migration exists.
"""
import importlib.util
from pathlib import Path
from typing import Sequence, Union

from alembic import op

revision: str = "o5f8h0j2l4n6"
down_revision: Union[str, None] = "n4e7g9i1k3m5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STATUSES = (
    "SUBMITTED", "AI_PROCESSING", "AI_FAILED", "AI_EVALUATED", "TEACHER_ASSIGNMENT_FAILED", "WAITING_FOR_TEACHER", "TEACHER_REVIEWING", "TEACHER_REVIEW_COMPLETED",
    "ADMIN_ASSIGNMENT_FAILED", "WAITING_FOR_ADMIN", "ADMIN_REVIEWING", "REVISION_REQUESTED", "ADMIN_APPROVED", "ADMIN_REJECTED",
)
# The single definition of the status graph (the service reads nothing else: the database refuses any other step).
TRANSITIONS = (
    ("SUBMITTED", "AI_PROCESSING"),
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
_EDGES = ", ".join(f"'{a}>{b}'" for a, b in TRANSITIONS)


def _in(values) -> str:  # noqa: ANN001
    return ", ".join(f"'{v}'" for v in values)


# old -> new. The order matters for the name replacement below (longest first, `demo_config` last).
RENAMES = (
    ("demo_workflow_configs", "speaking_review_routing"), ("demo_workflow_events", "speaking_review_events"), ("demo_teacher_reviews", "speaking_review_assessments"),
    ("demo_admin_decisions", "speaking_review_decisions"), ("demo_submissions", "speaking_reviews"), ("demo_config", "speaking_review_routing"),
)
TABLES = RENAMES[:5]
APPEND_ONLY = ("speaking_review_routing", "speaking_review_assessments", "speaking_review_decisions", "speaking_review_events")
OLD_CODE = "'DEMO-S-' || upper(left(encode(sha256(convert_to('tlearn-demo|' || student_id::text, 'UTF8')), 'hex'), 8))"


def _rename_objects(pairs) -> None:  # noqa: ANN001
    """Constraints, indexes and identity sequences follow their table's name."""
    for old, new in pairs:
        op.execute(f"""DO $$ DECLARE r record; BEGIN
  FOR r IN SELECT conrelid::regclass AS t, conname AS n FROM pg_constraint WHERE connamespace = 'public'::regnamespace AND conname LIKE '%{old}%' LOOP
    EXECUTE format('ALTER TABLE %s RENAME CONSTRAINT %I TO %I', r.t, r.n, replace(r.n, '{old}', '{new}'));
  END LOOP;
  FOR r IN SELECT relname AS n, relkind AS k FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind IN ('i', 'S') AND relname LIKE '%{old}%' LOOP
    EXECUTE format('ALTER %s %I RENAME TO %I', CASE r.k WHEN 'i' THEN 'INDEX' ELSE 'SEQUENCE' END, r.n, replace(r.n, '{old}', '{new}'));
  END LOOP;
END $$""")


FUNCTIONS = (
    """CREATE FUNCTION speaking_review_routing_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.enabled THEN
    IF NOT EXISTS (SELECT 1 FROM users WHERE id = NEW.teacher_id AND role::text = 'teacher') THEN RAISE EXCEPTION 'speaking_review_routing: the designated Teacher is not an existing teacher account'; END IF;
    IF NOT EXISTS (SELECT 1 FROM users WHERE id = NEW.admin_id AND role::text = 'admin') THEN RAISE EXCEPTION 'speaking_review_routing: the designated Admin is not an existing admin account'; END IF;
  END IF;
  RETURN NEW;
END $$""",
    f"""CREATE FUNCTION speaking_review_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'speaking_reviews: rows are never deleted'; END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'SUBMITTED' OR NEW.workflow_label <> 'SPEAKING_REVIEW' OR NEW.ai_evaluated_at IS NOT NULL OR NEW.ai_result IS NOT NULL OR NEW.student_code IS NOT NULL OR NEW.teacher_id IS NOT NULL OR NEW.admin_id IS NOT NULL THEN
      RAISE EXCEPTION 'speaking_reviews: a row starts as SUBMITTED with no result and no assignment'; END IF;
    IF NOT EXISTS (SELECT 1 FROM speaking_submissions s JOIN users u ON u.id = s.user_id WHERE s.id = NEW.submission_id AND s.user_id = NEW.student_id AND u.role::text = 'student') THEN
      RAISE EXCEPTION 'speaking_reviews: the submission does not belong to that student'; END IF;
    RETURN NEW;
  END IF;
  IF (NEW.submission_id, NEW.student_id, NEW.student_code, NEW.workflow_label, NEW.created_at) IS DISTINCT FROM (OLD.submission_id, OLD.student_id, OLD.student_code, OLD.workflow_label, OLD.created_at) THEN
    RAISE EXCEPTION 'speaking_reviews: identity columns are immutable'; END IF;
  IF NEW.ai_result IS DISTINCT FROM OLD.ai_result THEN RAISE EXCEPTION 'speaking_reviews: the AI result is stored once, in speaking_submissions'; END IF;
  IF OLD.ai_evaluated_at IS NOT NULL AND (NEW.ai_model, NEW.ai_evaluated_at) IS DISTINCT FROM (OLD.ai_model, OLD.ai_evaluated_at) THEN
    RAISE EXCEPTION 'speaking_reviews: the provenance of the AI result is immutable'; END IF;
  IF OLD.teacher_id IS NOT NULL AND NEW.teacher_id IS DISTINCT FROM OLD.teacher_id AND OLD.status <> 'TEACHER_ASSIGNMENT_FAILED' THEN
    RAISE EXCEPTION 'speaking_reviews: the Teacher may only be reassigned after a failed assignment'; END IF;
  IF OLD.admin_id IS NOT NULL AND NEW.admin_id IS DISTINCT FROM OLD.admin_id AND OLD.status <> 'ADMIN_ASSIGNMENT_FAILED' THEN
    RAISE EXCEPTION 'speaking_reviews: the Admin may only be reassigned after a failed assignment'; END IF;
  IF NEW.review_round <> OLD.review_round AND NOT (NEW.review_round = OLD.review_round + 1 AND OLD.status = 'REVISION_REQUESTED') THEN
    RAISE EXCEPTION 'speaking_reviews: the review round only advances after a revision request'; END IF;
  IF NEW.status IS DISTINCT FROM OLD.status THEN
    IF (OLD.status || '>' || NEW.status) <> ALL (ARRAY[{_EDGES}]) THEN RAISE EXCEPTION 'speaking_reviews: transition % -> % is not allowed', OLD.status, NEW.status; END IF;
    IF NEW.status = 'AI_EVALUATED' AND (NEW.ai_evaluated_at IS NULL OR NOT EXISTS (SELECT 1 FROM speaking_submissions s WHERE s.id = NEW.submission_id AND s.status::text = 'completed' AND jsonb_typeof(s.evaluation) = 'object')) THEN
      RAISE EXCEPTION 'speaking_reviews: AI_EVALUATED needs the stored result of a completed submission'; END IF;
    IF NEW.status = 'WAITING_FOR_TEACHER' AND NEW.teacher_id IS NULL THEN RAISE EXCEPTION 'speaking_reviews: no Teacher assigned'; END IF;
    IF NEW.status = 'WAITING_FOR_ADMIN' AND NEW.admin_id IS NULL THEN RAISE EXCEPTION 'speaking_reviews: no Admin assigned'; END IF;
    IF NEW.status = 'TEACHER_REVIEW_COMPLETED' AND NOT EXISTS (SELECT 1 FROM speaking_review_assessments r WHERE r.submission_id = NEW.submission_id AND r.review_round = NEW.review_round AND r.teacher_id = NEW.teacher_id) THEN
      RAISE EXCEPTION 'speaking_reviews: no Teacher review recorded for this round'; END IF;
    IF NEW.status IN ('ADMIN_APPROVED', 'ADMIN_REJECTED', 'REVISION_REQUESTED') AND NOT EXISTS (SELECT 1 FROM speaking_review_decisions d WHERE d.submission_id = NEW.submission_id AND d.review_round = NEW.review_round
         AND d.admin_id = NEW.admin_id AND d.decision = CASE NEW.status WHEN 'ADMIN_APPROVED' THEN 'APPROVE' WHEN 'ADMIN_REJECTED' THEN 'REJECT' ELSE 'REQUEST_REVISION' END) THEN
      RAISE EXCEPTION 'speaking_reviews: no matching Admin decision recorded for this round'; END IF;
  END IF;
  NEW.updated_at := clock_timestamp();
  RETURN NEW;
END $$""",
    """CREATE FUNCTION speaking_review_audit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO speaking_review_events (submission_id, from_status, to_status, actor_id, actor_kind, note, failure_code) VALUES (NEW.submission_id, NULL, NEW.status, NEW.last_actor_id, NEW.last_actor_kind, NEW.last_note, NEW.failure_code);
  ELSIF NEW.status IS DISTINCT FROM OLD.status THEN
    INSERT INTO speaking_review_events (submission_id, from_status, to_status, actor_id, actor_kind, note, failure_code) VALUES (NEW.submission_id, OLD.status, NEW.status, NEW.last_actor_id, NEW.last_actor_kind, NEW.last_note, NEW.failure_code);
  END IF;
  RETURN NULL;
END $$""",
    """CREATE FUNCTION speaking_submission_reviewed_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.evaluation IS NOT NULL AND NEW.evaluation IS DISTINCT FROM OLD.evaluation
     AND EXISTS (SELECT 1 FROM speaking_reviews r WHERE r.submission_id = OLD.id AND r.ai_evaluated_at IS NOT NULL) THEN
    RAISE EXCEPTION 'speaking_submissions: the AI result of a submission in review is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END $$""",
    """CREATE FUNCTION training_revision_blind_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.independent AND EXISTS (SELECT 1 FROM training_samples t JOIN speaking_reviews r ON r.submission_id = t.source_record_id
                                 WHERE t.id = NEW.sample_id AND t.source_type::text = 'student' AND r.teacher_id = NEW.author_user_id) THEN
    RAISE EXCEPTION 'an independent revision cannot be recorded by the Teacher who saw the AI score in the Speaking review' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END $$""",
)

TRIGGERS = (
    "CREATE TRIGGER trg_speaking_review_routing_guard BEFORE INSERT ON speaking_review_routing FOR EACH ROW EXECUTE FUNCTION speaking_review_routing_guard()",
    "CREATE TRIGGER trg_speaking_review_guard BEFORE INSERT OR UPDATE OR DELETE ON speaking_reviews FOR EACH ROW EXECUTE FUNCTION speaking_review_guard()",
    "CREATE TRIGGER trg_speaking_review_audit AFTER INSERT OR UPDATE ON speaking_reviews FOR EACH ROW EXECUTE FUNCTION speaking_review_audit()",
    "CREATE TRIGGER trg_speaking_submission_reviewed_guard BEFORE UPDATE OF evaluation ON speaking_submissions FOR EACH ROW EXECUTE FUNCTION speaking_submission_reviewed_guard()",
    "CREATE TRIGGER trg_training_revision_blind_guard BEFORE INSERT ON training_sample_revisions FOR EACH ROW EXECUTE FUNCTION training_revision_blind_guard()",
) + tuple(f"CREATE TRIGGER trg_{t}_append_only BEFORE UPDATE OR DELETE ON {t} FOR EACH ROW EXECUTE FUNCTION training_append_only()" for t in APPEND_ONLY)


def _previous():  # noqa: ANN202
    """The parent migration's own function and trigger definitions (used only by downgrade)."""
    spec = importlib.util.spec_from_file_location("_n4e7_demo_workflow", Path(__file__).with_name("n4e7g9i1k3m5_demo_workflow.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _drop_triggers(names) -> None:  # noqa: ANN001
    for trigger, table in names:
        op.execute(f"DROP TRIGGER {trigger} ON {table}")


def upgrade() -> None:
    op.execute("LOCK TABLE demo_submissions, speaking_submissions IN SHARE ROW EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM demo_submissions d JOIN speaking_submissions s ON s.id = d.submission_id WHERE d.ai_result IS NOT NULL AND d.ai_result IS DISTINCT FROM s.evaluation) THEN
    RAISE EXCEPTION 'REFUSING o5f8h0j2l4n6: an AI result copy differs from its original. Nothing was changed.'; END IF;
  IF EXISTS (SELECT 1 FROM demo_submissions WHERE (ai_result IS NULL) <> (ai_evaluated_at IS NULL)) THEN
    RAISE EXCEPTION 'REFUSING o5f8h0j2l4n6: an AI result copy has no evaluation time (or the reverse). Nothing was changed.'; END IF;
END $$""")
    _drop_triggers([("trg_demo_config_guard", "demo_workflow_configs"), ("trg_demo_submission_guard", "demo_submissions"), ("trg_demo_submission_audit", "demo_submissions")]
                   + [(f"trg_{t}_append_only", t) for t in ("demo_workflow_configs", "demo_teacher_reviews", "demo_admin_decisions", "demo_workflow_events")])
    for f in ("demo_submission_audit", "demo_submission_guard", "demo_config_guard"):
        op.execute(f"DROP FUNCTION {f}()")
    for old, new in TABLES:
        op.execute(f"ALTER TABLE {old} RENAME TO {new}")
    _rename_objects(RENAMES)

    op.execute("ALTER TABLE speaking_reviews ALTER COLUMN student_code DROP NOT NULL, DROP CONSTRAINT ck_speaking_reviews_status, DROP CONSTRAINT speaking_reviews_workflow_label_check")
    op.execute("UPDATE speaking_reviews SET status = 'SUBMITTED' WHERE status = 'DEMO_SUBMITTED'")      # a submission that is queued at this moment; its audit rows stay as they were written
    op.execute("ALTER TABLE speaking_reviews ALTER COLUMN status SET DEFAULT 'SUBMITTED', ALTER COLUMN workflow_label SET DEFAULT 'SPEAKING_REVIEW'")
    op.execute("COMMENT ON COLUMN speaking_reviews.ai_result IS 'history of the demo period only; the AI result is speaking_submissions.evaluation'")
    op.execute("COMMENT ON COLUMN speaking_reviews.student_code IS 'history of the demo period only; never written any more'")
    op.execute(f"ALTER TABLE speaking_reviews ADD CONSTRAINT ck_speaking_reviews_status CHECK (status IN ({_in(STATUSES)})), "
               "ADD CONSTRAINT speaking_reviews_workflow_label_check CHECK (workflow_label IN ('SPEAKING_REVIEW', 'DEMO_WORKFLOW'))")
    op.execute("ALTER TABLE speaking_review_assessments DROP CONSTRAINT speaking_review_assessments_label_type_check, ALTER COLUMN label_type SET DEFAULT 'SINGLE_TEACHER_REVIEW', "
               "ADD CONSTRAINT speaking_review_assessments_label_type_check CHECK (label_type IN ('SINGLE_TEACHER_REVIEW', 'DEMO_TEACHER_REVIEW'))")
    for stmt in FUNCTIONS + TRIGGERS:
        op.execute(stmt)


def downgrade() -> None:
    old = _previous()
    op.execute("LOCK TABLE speaking_reviews, speaking_submissions IN SHARE ROW EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM speaking_reviews WHERE workflow_label <> 'DEMO_WORKFLOW') OR EXISTS (SELECT 1 FROM speaking_review_assessments WHERE label_type <> 'DEMO_TEACHER_REVIEW') THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of o5f8h0j2l4n6: Speaking reviews made after this migration exist. Nothing was changed.';
  END IF;
END $$""")
    _drop_triggers([("trg_speaking_review_routing_guard", "speaking_review_routing"), ("trg_speaking_review_guard", "speaking_reviews"), ("trg_speaking_review_audit", "speaking_reviews"),
                    ("trg_speaking_submission_reviewed_guard", "speaking_submissions"), ("trg_training_revision_blind_guard", "training_sample_revisions")]
                   + [(f"trg_{t}_append_only", t) for t in APPEND_ONLY])
    for f in ("training_revision_blind_guard", "speaking_submission_reviewed_guard", "speaking_review_audit", "speaking_review_guard", "speaking_review_routing_guard"):
        op.execute(f"DROP FUNCTION {f}()")
    op.execute("ALTER TABLE speaking_review_assessments DROP CONSTRAINT speaking_review_assessments_label_type_check, ALTER COLUMN label_type SET DEFAULT 'DEMO_TEACHER_REVIEW', "
               "ADD CONSTRAINT speaking_review_assessments_label_type_check CHECK (label_type = 'DEMO_TEACHER_REVIEW')")
    op.execute("ALTER TABLE speaking_reviews DROP CONSTRAINT ck_speaking_reviews_status, DROP CONSTRAINT speaking_reviews_workflow_label_check")
    op.execute("UPDATE speaking_reviews SET status = 'DEMO_SUBMITTED' WHERE status = 'SUBMITTED'")
    op.execute(f"UPDATE speaking_reviews SET student_code = {OLD_CODE} WHERE student_code IS NULL")
    op.execute("UPDATE speaking_reviews r SET ai_result = s.evaluation FROM speaking_submissions s WHERE s.id = r.submission_id AND r.ai_evaluated_at IS NOT NULL AND r.ai_result IS NULL")
    op.execute("ALTER TABLE speaking_reviews ALTER COLUMN student_code SET NOT NULL, ALTER COLUMN status SET DEFAULT 'DEMO_SUBMITTED', ALTER COLUMN workflow_label SET DEFAULT 'DEMO_WORKFLOW'")
    op.execute("COMMENT ON COLUMN speaking_reviews.ai_result IS NULL")
    op.execute("COMMENT ON COLUMN speaking_reviews.student_code IS NULL")
    op.execute(f"ALTER TABLE speaking_reviews ADD CONSTRAINT ck_speaking_reviews_status CHECK (status IN ({_in(old.STATUSES)})), "
               "ADD CONSTRAINT speaking_reviews_workflow_label_check CHECK (workflow_label = 'DEMO_WORKFLOW')")
    op.execute("ALTER TABLE speaking_review_routing RENAME CONSTRAINT ck_speaking_review_routing_people TO ck_demo_config_people")
    for o, n in TABLES:
        op.execute(f"ALTER TABLE {n} RENAME TO {o}")
    _rename_objects([(n, o) for o, n in TABLES])
    for stmt in old.FUNCTIONS + old.TRIGGERS:
        op.execute(stmt)
