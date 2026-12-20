"""Round 14 (owner decisions A, B, D): purpose-specific per-recording consent, two independent Teacher reviews for gold/training data with adjudication, and adult verification limited to
approved methods. ADDITIVE: new columns (with defaults or NULL), new append-only tables, new guard triggers. No existing row is read for a decision, changed or back-filled.

A  training_consents.purpose        the per-recording consent states its purpose explicitly ('teacher_review'). AI-training consent is a DIFFERENT purpose and lives elsewhere (user_consents.ai_training);
                                    neither implies the other.
B  training_gold_review_configs     proposed agreement criteria (versioned, append-only). NOTHING is approved by this migration.
   training_gold_config_decisions   approve / revoke decisions by an Admin with a reason (append-only). The current criteria = the most recently approved config whose latest decision is `approved`.
   training_gold_evaluations        one row per completed pair of independent Teacher reviews: agreement / disagreement / criteria_not_approved (append-only, checked against the reviews and the config).
   training_sample_adjudications    the resolution of a disagreement by a THIRD Teacher (not one of the two reviewers, not the owner), with a rationale (append-only, one per evaluation).
   guards                           a Teacher cannot submit twice for the same sample in the same review round; a Teacher cannot review their own recording; at most two Teacher reviews per round;
                                    a student/teacher-source sample reaches `pending_admin` ONLY with an agreement evaluation or an adjudication of the current round; a dataset member needs the same.
   A review round starts at the sample's latest Admin `needs_correction` decision (or at creation).
D  training_adult_attestations      + method (closed list) + evidence_ref (opaque reference, never a document). New `adult` rows need both (NOT VALID: legacy rows are left untouched).
                                    `synthetic_test_only` is refused unless the transaction sets tlearn.allow_synthetic_adult = 'on' (scratch tests only); an `adult` row for a STUDENT account is refused
                                    unless the transaction sets tlearn.allow_student_adult = 'on' (owner decision D: the pilot is limited to adult Teachers/staff); the actor must be an Admin.
Downgrade refuses while any new row exists. Parent: c1y5v7x9t1z3."""
from typing import Sequence, Union

from alembic import op

revision: str = "d2a7x9z1v3b5"
down_revision: Union[str, None] = "c1y5v7x9t1z3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ROUND_START = """COALESCE((SELECT max(r.created_at) FROM training_sample_reviews r WHERE r.sample_id = {s} AND r.stage = 'admin' AND r.decision = 'needs_correction'), '-infinity'::timestamptz)"""

UP = [
    # ---------------------------------------------------------------- A: purpose-specific per-recording consent
    "ALTER TABLE training_consents ADD COLUMN purpose varchar(20) NOT NULL DEFAULT 'teacher_review'",
    "ALTER TABLE training_consents ADD CONSTRAINT ck_training_consents_purpose CHECK (purpose = 'teacher_review')",
    # ---------------------------------------------------------------- D: adult verification method + evidence reference
    "ALTER TABLE training_adult_attestations ADD COLUMN method varchar(40)",
    "ALTER TABLE training_adult_attestations ADD COLUMN evidence_ref varchar(80)",
    """ALTER TABLE training_adult_attestations ADD CONSTRAINT ck_adult_method CHECK (method IS NULL OR method IN
       ('staff_hr_record', 'registrar_record', 'in_person_id_check', 'signed_declaration_checked', 'synthetic_test_only'))""",
    """ALTER TABLE training_adult_attestations ADD CONSTRAINT ck_adult_requires_method_and_evidence CHECK
       (status <> 'adult' OR (method IS NOT NULL AND evidence_ref IS NOT NULL AND char_length(trim(evidence_ref)) > 0)) NOT VALID""",
    """CREATE OR REPLACE FUNCTION training_adult_attestations_guard() RETURNS trigger AS $$
DECLARE actor_role text; target_role text;
BEGIN
  SELECT role::text INTO actor_role FROM users WHERE id = NEW.set_by;
  SELECT role::text INTO target_role FROM users WHERE id = NEW.user_id;
  IF actor_role IS DISTINCT FROM 'admin' THEN RAISE EXCEPTION 'only an Admin can record an adult verification' USING ERRCODE = 'integrity_constraint_violation'; END IF;
  IF target_role IS NULL OR target_role NOT IN ('student', 'teacher') THEN RAISE EXCEPTION 'adult status applies to student or teacher accounts only' USING ERRCODE = 'integrity_constraint_violation'; END IF;
  IF NEW.status = 'adult' THEN
    IF NEW.method = 'synthetic_test_only' AND COALESCE(current_setting('tlearn.allow_synthetic_adult', true), '') <> 'on' THEN
      RAISE EXCEPTION 'a synthetic test verification is refused outside scratch tests' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF target_role = 'student' AND COALESCE(current_setting('tlearn.allow_student_adult', true), '') <> 'on' THEN
      RAISE EXCEPTION 'adult verification is limited to Teacher/staff accounts (owner decision D)' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    "CREATE TRIGGER trg_adult_attestations_guard BEFORE INSERT ON training_adult_attestations FOR EACH ROW EXECUTE FUNCTION training_adult_attestations_guard()",
    # ---------------------------------------------------------------- B: gold review criteria (proposed, never approved here)
    """CREATE TABLE training_gold_review_configs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  version varchar(40) NOT NULL UNIQUE,
  criteria jsonb NOT NULL,
  note text,
  created_by uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_gold_config_criteria CHECK (jsonb_typeof(criteria) = 'object')
)""",
    "CREATE TRIGGER trg_gold_configs_append_only BEFORE UPDATE OR DELETE ON training_gold_review_configs FOR EACH ROW EXECUTE FUNCTION training_append_only()",
    """CREATE TABLE training_gold_config_decisions (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  config_id uuid NOT NULL REFERENCES training_gold_review_configs(id) ON DELETE RESTRICT,
  decision varchar(10) NOT NULL,
  actor_user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  reason text NOT NULL,
  authorization_ref text,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_gold_decision CHECK (decision IN ('approved', 'revoked')),
  CONSTRAINT ck_gold_decision_reason CHECK (char_length(trim(reason)) > 0)
)""",
    """CREATE OR REPLACE FUNCTION training_gold_config_decisions_guard() RETURNS trigger AS $$
BEGIN
  IF COALESCE((SELECT role::text FROM users WHERE id = NEW.actor_user_id), '') <> 'admin' THEN
    RAISE EXCEPTION 'only an Admin can approve or revoke gold-review criteria' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.decision = 'approved' AND (NEW.authorization_ref IS NULL OR char_length(trim(NEW.authorization_ref)) = 0) THEN
    RAISE EXCEPTION 'approving criteria needs the owner authorization reference' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    "CREATE TRIGGER trg_gold_decisions_guard BEFORE INSERT ON training_gold_config_decisions FOR EACH ROW EXECUTE FUNCTION training_gold_config_decisions_guard()",
    "CREATE TRIGGER trg_gold_decisions_append_only BEFORE UPDATE OR DELETE ON training_gold_config_decisions FOR EACH ROW EXECUTE FUNCTION training_append_only()",
    """CREATE OR REPLACE FUNCTION training_gold_current_config() RETURNS uuid AS $$
  SELECT d.config_id FROM training_gold_config_decisions d
   WHERE d.decision = 'approved'
     AND NOT EXISTS (SELECT 1 FROM training_gold_config_decisions x WHERE x.config_id = d.config_id AND x.id > d.id)
   ORDER BY d.id DESC LIMIT 1
$$ LANGUAGE sql STABLE""",
    # ---------------------------------------------------------------- B: evaluations of a pair of independent reviews
    """CREATE TABLE training_gold_evaluations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  sample_id uuid NOT NULL REFERENCES training_samples(id) ON DELETE RESTRICT,
  review_ids uuid[] NOT NULL,
  reviewer_ids uuid[] NOT NULL,
  config_id uuid REFERENCES training_gold_review_configs(id) ON DELETE RESTRICT,
  outcome varchar(24) NOT NULL,
  detail jsonb NOT NULL DEFAULT '{}',
  consensus jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_gold_eval_outcome CHECK (outcome IN ('agreement', 'disagreement', 'criteria_not_approved')),
  CONSTRAINT ck_gold_eval_pair CHECK (cardinality(review_ids) = 2 AND cardinality(reviewer_ids) = 2 AND reviewer_ids[1] <> reviewer_ids[2]),
  CONSTRAINT ck_gold_eval_config CHECK ((outcome = 'criteria_not_approved') = (config_id IS NULL))
)""",
    "CREATE INDEX ix_gold_evaluations_sample ON training_gold_evaluations (sample_id, created_at)",
    f"""CREATE OR REPLACE FUNCTION training_gold_evaluations_guard() RETURNS trigger AS $$
DECLARE n integer; rs timestamptz;
BEGIN
  rs := {ROUND_START.format(s='NEW.sample_id')};
  SELECT count(*) INTO n FROM training_sample_reviews r JOIN users u ON u.id = r.reviewer_user_id
   WHERE r.id = ANY(NEW.review_ids) AND r.sample_id = NEW.sample_id AND r.stage = 'teacher' AND r.decision = 'submitted' AND r.created_at > rs
     AND u.role::text = 'teacher' AND r.reviewer_user_id = ANY(NEW.reviewer_ids);
  IF n <> 2 THEN RAISE EXCEPTION 'an evaluation needs exactly two submitted Teacher reviews of the current round by the two named reviewers' USING ERRCODE = 'integrity_constraint_violation'; END IF;
  IF NEW.config_id IS NOT NULL AND NEW.config_id IS DISTINCT FROM training_gold_current_config() THEN
    RAISE EXCEPTION 'agreement can only be judged with the currently approved criteria' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.config_id IS NULL AND training_gold_current_config() IS NOT NULL THEN
    RAISE EXCEPTION 'approved criteria exist: the pair must be judged with them' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    "CREATE TRIGGER trg_gold_evaluations_guard BEFORE INSERT ON training_gold_evaluations FOR EACH ROW EXECUTE FUNCTION training_gold_evaluations_guard()",
    "CREATE TRIGGER trg_gold_evaluations_append_only BEFORE UPDATE OR DELETE ON training_gold_evaluations FOR EACH ROW EXECUTE FUNCTION training_append_only()",
    # ---------------------------------------------------------------- B: adjudication by a third Teacher
    """CREATE TABLE training_sample_adjudications (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  sample_id uuid NOT NULL REFERENCES training_samples(id) ON DELETE RESTRICT,
  evaluation_id uuid NOT NULL UNIQUE REFERENCES training_gold_evaluations(id) ON DELETE RESTRICT,
  adjudicator_user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  final_scores jsonb NOT NULL,
  final_transcript text,
  rationale text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_adjudication_rationale CHECK (char_length(trim(rationale)) > 0),
  CONSTRAINT ck_adjudication_scores CHECK (jsonb_typeof(final_scores) = 'object')
)""",
    """CREATE OR REPLACE FUNCTION training_sample_adjudications_guard() RETURNS trigger AS $$
DECLARE ev training_gold_evaluations%ROWTYPE; owner uuid;
BEGIN
  SELECT * INTO ev FROM training_gold_evaluations WHERE id = NEW.evaluation_id;
  IF ev.id IS NULL OR ev.sample_id <> NEW.sample_id OR ev.outcome <> 'disagreement' THEN
    RAISE EXCEPTION 'only a disagreement of this sample can be adjudicated' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF COALESCE((SELECT role::text FROM users WHERE id = NEW.adjudicator_user_id), '') <> 'teacher' THEN
    RAISE EXCEPTION 'the adjudicator must be a Teacher' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.adjudicator_user_id = ANY(ev.reviewer_ids) THEN
    RAISE EXCEPTION 'a reviewer of the pair cannot adjudicate it' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT owner_user_id INTO owner FROM training_samples WHERE id = NEW.sample_id;
  IF owner = NEW.adjudicator_user_id THEN RAISE EXCEPTION 'the owner of a recording cannot adjudicate it' USING ERRCODE = 'integrity_constraint_violation'; END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    "CREATE TRIGGER trg_adjudications_guard BEFORE INSERT ON training_sample_adjudications FOR EACH ROW EXECUTE FUNCTION training_sample_adjudications_guard()",
    "CREATE TRIGGER trg_adjudications_append_only BEFORE UPDATE OR DELETE ON training_sample_adjudications FOR EACH ROW EXECUTE FUNCTION training_append_only()",
    # ---------------------------------------------------------------- B: completion of the gold review of the CURRENT round
    f"""CREATE OR REPLACE FUNCTION training_gold_review_complete(smp uuid) RETURNS boolean AS $$
  SELECT EXISTS (SELECT 1 FROM training_gold_evaluations e WHERE e.sample_id = smp AND e.outcome = 'agreement' AND e.created_at > {ROUND_START.format(s='smp')})
      OR EXISTS (SELECT 1 FROM training_sample_adjudications a WHERE a.sample_id = smp AND a.created_at > {ROUND_START.format(s='smp')})
$$ LANGUAGE sql STABLE""",
    # ---------------------------------------------------------------- B: one review per Teacher per round, never the owner, at most two
    f"""CREATE OR REPLACE FUNCTION training_reviews_gold_guard() RETURNS trigger AS $$
DECLARE smp training_samples%ROWTYPE; rs timestamptz; n integer;
BEGIN
  IF NEW.stage <> 'teacher' OR NEW.decision <> 'submitted' THEN RETURN NEW; END IF;
  SELECT * INTO smp FROM training_samples WHERE id = NEW.sample_id;
  IF smp.source_type NOT IN ('student', 'teacher') THEN RETURN NEW; END IF;
  IF COALESCE((SELECT role::text FROM users WHERE id = NEW.reviewer_user_id), '') <> 'teacher' THEN
    RAISE EXCEPTION 'a gold review must be submitted by a Teacher' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF smp.owner_user_id = NEW.reviewer_user_id THEN
    RAISE EXCEPTION 'a Teacher cannot review their own recording for gold data' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  rs := {ROUND_START.format(s='NEW.sample_id')};
  IF EXISTS (SELECT 1 FROM training_sample_reviews r WHERE r.sample_id = NEW.sample_id AND r.stage = 'teacher' AND r.decision = 'submitted'
             AND r.created_at > rs AND r.reviewer_user_id = NEW.reviewer_user_id) THEN
    RAISE EXCEPTION 'this Teacher already reviewed this sample in this round' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT count(*) INTO n FROM training_sample_reviews r WHERE r.sample_id = NEW.sample_id AND r.stage = 'teacher' AND r.decision = 'submitted' AND r.created_at > rs;
  IF n >= 2 THEN RAISE EXCEPTION 'two independent Teacher reviews already exist in this round' USING ERRCODE = 'integrity_constraint_violation'; END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    "CREATE TRIGGER trg_training_reviews_gold_guard BEFORE INSERT ON training_sample_reviews FOR EACH ROW EXECUTE FUNCTION training_reviews_gold_guard()",
    """CREATE OR REPLACE FUNCTION training_samples_gold_guard() RETURNS trigger AS $$
BEGIN
  IF NEW.status IS DISTINCT FROM OLD.status AND OLD.status = 'pending_teacher_review' AND NEW.status = 'pending_admin'
     AND NEW.source_type IN ('student', 'teacher') AND NOT training_gold_review_complete(NEW.id) THEN
    RAISE EXCEPTION 'two independent Teacher reviews in agreement (or an adjudication) are required before Admin review' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    "CREATE TRIGGER trg_training_samples_gold_guard BEFORE UPDATE ON training_samples FOR EACH ROW EXECUTE FUNCTION training_samples_gold_guard()",
    """CREATE OR REPLACE FUNCTION training_members_gold_guard() RETURNS trigger AS $$
DECLARE st text;
BEGIN
  SELECT source_type::text INTO st FROM training_samples WHERE id = NEW.sample_id;
  IF st IN ('student', 'teacher') AND NOT training_gold_review_complete(NEW.sample_id) THEN
    RAISE EXCEPTION 'a dataset member needs a complete two-Teacher gold review' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    "CREATE TRIGGER trg_training_members_gold_guard BEFORE INSERT ON training_dataset_members FOR EACH ROW EXECUTE FUNCTION training_members_gold_guard()",
]

NEW_TABLES = ("training_sample_adjudications", "training_gold_evaluations", "training_gold_config_decisions", "training_gold_review_configs")


def upgrade() -> None:
    for stmt in UP:
        op.execute(stmt)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM training_gold_review_configs) OR EXISTS (SELECT 1 FROM training_gold_evaluations) OR EXISTS (SELECT 1 FROM training_sample_adjudications)
     OR EXISTS (SELECT 1 FROM training_adult_attestations WHERE method IS NOT NULL OR evidence_ref IS NOT NULL) THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of d2a7x9z1v3b5: gold-review or verification evidence exists. Nothing was changed.';
  END IF;
END $$""")
    for stmt in (
        "DROP TRIGGER IF EXISTS trg_training_members_gold_guard ON training_dataset_members", "DROP FUNCTION IF EXISTS training_members_gold_guard()",
        "DROP TRIGGER IF EXISTS trg_training_samples_gold_guard ON training_samples", "DROP FUNCTION IF EXISTS training_samples_gold_guard()",
        "DROP TRIGGER IF EXISTS trg_training_reviews_gold_guard ON training_sample_reviews", "DROP FUNCTION IF EXISTS training_reviews_gold_guard()",
        "DROP FUNCTION IF EXISTS training_gold_review_complete(uuid)",
        *[f"DROP TABLE {t}" for t in NEW_TABLES],
        "DROP FUNCTION IF EXISTS training_sample_adjudications_guard()", "DROP FUNCTION IF EXISTS training_gold_evaluations_guard()",
        "DROP FUNCTION IF EXISTS training_gold_current_config()", "DROP FUNCTION IF EXISTS training_gold_config_decisions_guard()",
        "DROP TRIGGER IF EXISTS trg_adult_attestations_guard ON training_adult_attestations", "DROP FUNCTION IF EXISTS training_adult_attestations_guard()",
        "ALTER TABLE training_adult_attestations DROP CONSTRAINT IF EXISTS ck_adult_requires_method_and_evidence",
        "ALTER TABLE training_adult_attestations DROP CONSTRAINT IF EXISTS ck_adult_method",
        "ALTER TABLE training_adult_attestations DROP COLUMN IF EXISTS evidence_ref", "ALTER TABLE training_adult_attestations DROP COLUMN IF EXISTS method",
        "ALTER TABLE training_consents DROP CONSTRAINT IF EXISTS ck_training_consents_purpose", "ALTER TABLE training_consents DROP COLUMN IF EXISTS purpose",
    ):
        op.execute(stmt)
