"""Final integration round: first-login STUDENT participation (account-level, append-only), an append-only audit of the system's training-submission decisions, and a teacher rejection.
ADDITIVE ONLY (two new tables, two helper objects, one replaced guard function).

  * `training_participation`      the student's standing decision made at first login / in settings (granted | declined | withdrawn). It is NOT the per-recording consent: when a recording is scored the
                                   backend records a per-recording consent under the CURRENT approved policy (which keeps every Master 4.2 guard: owner, adult, version + hash, recorded-after-approval).
                                   A `granted` row needs the approved student policy (exact version + SHA-256) and an `adult` attestation; declining and withdrawing are always possible for the owner.
  * `training_submission_events`  append-only audit written by the application (no SECURITY DEFINER function): automatic submission, exclusion reasons (codes only), dataset ingestion and refusals.
                                   One `auto_submitted` event per recording (partial unique index) = a database-level idempotency fence.
  * `training_participation_effective(uuid)`: latest decision is `granted`, under the CURRENTLY approved student policy + hash, and the latest attestation is `adult`.
  * `training_student_capture_time(uuid)`  (owner decision D2, 2026-11-15) the ONE place a trusted CAPTURE timestamp of a student recording plugs in. The server submission / upload / registration time is NOT accepted
                                   as proof of when the audio was recorded, and the system stores no trustworthy capture timestamp, so the function returns NULL and `training_consents_guard()` (replaced here)
                                   refuses every `granted` per-recording consent: a student recording without a trusted capture time >= the approval of the CURRENT student policy cannot become training data (D9 stays BLOCKED).
  * `training_samples_guard()`    additionally allows `pending_teacher_review -> rejected` (a TEACHER rejection) and then REQUIRES a teacher `rejected` review row with a reason.
Parent: q8m3i5k7f9h1 (consent governance). Downgrade refuses while either new table holds a row; the original guard function is restored.
"""
import importlib.util
from pathlib import Path
from typing import Sequence, Union

from alembic import op

revision: str = "r9n4j6l8g0i2"
down_revision: Union[str, None] = "q8m3i5k7f9h1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = [
    """CREATE TABLE training_participation (
  seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  status training_consent_status NOT NULL,
  policy_version varchar(50) NOT NULL,
  policy_text_sha256 varchar(64) NOT NULL,
  source varchar(20) NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_participation_status CHECK (status::text IN ('granted', 'declined', 'withdrawn')),
  CONSTRAINT ck_participation_source CHECK (source IN ('first_login', 'settings')),
  CONSTRAINT ck_participation_sha_len CHECK (char_length(policy_text_sha256) = 64)
)""",
    "CREATE INDEX ix_training_participation_user ON training_participation (user_id, seq)",
    """CREATE TABLE training_submission_events (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  event_type varchar(40) NOT NULL,
  source_record_id uuid,
  sample_id uuid REFERENCES training_samples(id) ON DELETE RESTRICT,
  actor_user_id uuid REFERENCES users(id) ON DELETE RESTRICT,
  actor_kind varchar(10) NOT NULL,
  detail jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_submission_event_actor CHECK (actor_kind IN ('student', 'teacher', 'admin', 'system'))
)""",
    "CREATE INDEX ix_training_submission_events_record ON training_submission_events (source_record_id, id)",
    "CREATE INDEX ix_training_submission_events_sample ON training_submission_events (sample_id, id)",
    "CREATE UNIQUE INDEX uq_training_events_auto_submitted ON training_submission_events (source_record_id) WHERE event_type = 'auto_submitted'",
]

FUNCS = [
    # D2 - fail closed until a separately approved capture-timestamp design replaces this single function (same pattern as training_teacher_capture_time for teachers)
    """CREATE OR REPLACE FUNCTION training_student_capture_time(sub uuid) RETURNS timestamptz AS $$
  SELECT NULL::timestamptz
$$ LANGUAGE sql STABLE""",
    """CREATE OR REPLACE FUNCTION training_participation_effective(uid uuid) RETURNS boolean AS $$
  SELECT COALESCE((
    SELECT l.status::text = 'granted' AND EXISTS (SELECT 1 FROM training_consent_policy_versions p
                                                 WHERE p.audience = 'student' AND p.status = 'approved' AND p.version = l.policy_version
                                                   AND p.text_sha256 = l.policy_text_sha256)
    FROM (SELECT status, policy_version, policy_text_sha256 FROM training_participation WHERE user_id = uid ORDER BY seq DESC LIMIT 1) l
  ), false)
  AND COALESCE((SELECT a.status FROM training_adult_attestations a WHERE a.user_id = uid ORDER BY a.seq DESC LIMIT 1), 'unknown') = 'adult'
$$ LANGUAGE sql STABLE""",
    """CREATE OR REPLACE FUNCTION training_participation_guard() RETURNS trigger AS $$
DECLARE
  r text; pol training_consent_policy_versions%ROWTYPE; att varchar; latest text;
BEGIN
  SELECT role::text INTO r FROM users WHERE id = NEW.user_id;
  IF r IS DISTINCT FROM 'student' THEN
    RAISE EXCEPTION 'participation belongs to a student account' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT status::text INTO latest FROM training_participation WHERE user_id = NEW.user_id ORDER BY seq DESC LIMIT 1;
  IF NEW.status::text = 'withdrawn' THEN
    IF latest IS DISTINCT FROM 'granted' THEN
      RAISE EXCEPTION 'only a granted participation can be withdrawn' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;                                    -- withdrawal by the owner is never blocked by policy / adult / time rules
  END IF;
  IF NEW.status::text = 'declined' THEN
    IF latest = 'granted' THEN
      RAISE EXCEPTION 'a granted participation is ended by a withdrawal, not a decline' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
  END IF;
  SELECT * INTO pol FROM training_consent_policy_versions WHERE audience = 'student' AND version = NEW.policy_version AND status = 'approved';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'participation must be given under the currently approved student policy version' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF pol.text_sha256 IS DISTINCT FROM NEW.policy_text_sha256 THEN
    RAISE EXCEPTION 'participation hash does not match the approved policy text' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT status INTO att FROM training_adult_attestations WHERE user_id = NEW.user_id ORDER BY seq DESC LIMIT 1;
  IF att IS DISTINCT FROM 'adult' THEN
    RAISE EXCEPTION 'the account is not verified as an adult' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql""",
]

TRIGGERS = [
    "CREATE TRIGGER trg_participation_guard BEFORE INSERT ON training_participation FOR EACH ROW EXECUTE FUNCTION training_participation_guard()",
    "CREATE TRIGGER trg_participation_append_only BEFORE UPDATE OR DELETE ON training_participation FOR EACH ROW EXECUTE FUNCTION training_append_only()",
    "CREATE TRIGGER trg_submission_events_append_only BEFORE UPDATE OR DELETE ON training_submission_events FOR EACH ROW EXECUTE FUNCTION training_append_only()",
]


def _q8m3():
    spec = importlib.util.spec_from_file_location("_q8m3_for_r9", Path(__file__).with_name("q8m3i5k7f9h1_training_consent_policy_governance.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sub(text: str, old: str, new: str) -> str:
    """The fragment must occur EXACTLY ONCE: a silent no-op would leave a guard condition unchanged without anyone noticing."""
    if text.count(old) != 1:
        raise RuntimeError(f"migration r9n4j6l8g0i2: expected exactly one occurrence of the guard fragment, found {text.count(old)}: {old[:80]!r}")
    return text.replace(old, new, 1)


def _sample_guard() -> str:
    s = _q8m3()._sample_guard()
    s = _sub(s, "(OLD.status = 'pending_teacher_review' AND NEW.status IN ('pending_admin', 'withdrawn', 'audio_deleted'))",
             "(OLD.status = 'pending_teacher_review' AND NEW.status IN ('pending_admin', 'rejected', 'withdrawn', 'audio_deleted'))")
    s = _sub(s, "    IF NEW.status = 'pending_admin' AND OLD.status = 'pending_teacher_review' AND NEW.source_type = 'external' THEN",
             """    IF NEW.status = 'rejected' AND OLD.status = 'pending_teacher_review' AND NOT EXISTS (
         SELECT 1 FROM training_sample_reviews WHERE sample_id = NEW.id AND stage = 'teacher' AND decision = 'rejected'
         AND reason IS NOT NULL AND char_length(trim(reason)) > 0) THEN
      RAISE EXCEPTION 'a teacher rejection requires a teacher rejection review row with a reason' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.status = 'pending_admin' AND OLD.status = 'pending_teacher_review' AND NEW.source_type = 'external' THEN""")
    return s


def _consents_guard() -> str:
    """The q8m3 student consent guard with ONE change: the recording time is the trusted capture time (NULL = refused), no longer `speaking_submissions.submitted_at`."""
    g = next(f for f in _q8m3().FUNCS if "FUNCTION training_consents_guard" in f)
    g = _sub(g, "sub_user uuid; sub_at timestamptz; att varchar; latest training_consent_status;", "sub_user uuid; sub_at timestamptz; cap timestamptz; att varchar; latest training_consent_status;")
    g = _sub(g, """  IF sub_at < pol.approved_at THEN
    RAISE EXCEPTION 'the recording was made before this policy was approved' USING ERRCODE = 'integrity_constraint_violation';
  END IF;""", """  cap := training_student_capture_time(NEW.source_record_id);
  IF cap IS NULL THEN
    RAISE EXCEPTION 'the recording has no trusted capture timestamp, so it cannot be used for training' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF cap < pol.approved_at THEN
    RAISE EXCEPTION 'the recording was made before this policy was approved' USING ERRCODE = 'integrity_constraint_violation';
  END IF;""")
    return g


def upgrade() -> None:
    for stmt in TABLES:
        op.execute(stmt)
    for stmt in FUNCS:
        op.execute(stmt)
    for stmt in TRIGGERS:
        op.execute(stmt)
    op.execute(_consents_guard())
    op.execute(_sample_guard())


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM training_participation) OR EXISTS (SELECT 1 FROM training_submission_events) THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of r9n4j6l8g0i2: participation / submission-event tables hold evidence. Nothing was changed.';
  END IF;
END $$""")
    op.execute(_q8m3()._sample_guard())
    op.execute(next(f for f in _q8m3().FUNCS if "FUNCTION training_consents_guard" in f))
    for t in ("training_submission_events", "training_participation"):
        op.execute(f"DROP TABLE {t}")
    for f in ("training_student_capture_time(uuid)", "training_participation_guard()", "training_participation_effective(uuid)"):
        op.execute(f"DROP FUNCTION IF EXISTS {f}")
