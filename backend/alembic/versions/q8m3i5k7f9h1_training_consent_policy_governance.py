"""Master 4.2: Training-consent governance. ADDITIVE ONLY (new tables, two new enum values, replaced guard functions).

Owner decisions implemented here (D1-D12, 2026-11-15):
  * D12 / G1  policy versions with an immutable approved text, SHA-256, approving Admin id + time + reason, and an append-only event log written by the DATABASE (trigger), so an approval cannot happen without its event;
  * D8 / G2   a consent is effective only while it was given under the CURRENTLY approved policy version (functions training_student_consent_effective / training_staff_consent_effective);
  * D9        a consent can only be granted for a recording made AFTER the approval time of that policy (checked by trigger);
  * D6        only accounts whose latest append-only attestation is `adult` may consent (unknown / minor are refused), for STUDENTS and STAFF alike (owner decision 2026-11-15): checked when granting AND again in training_student_consent_effective / training_staff_consent_effective, so a later non-adult attestation stops any training use (withdrawal by the owner is never blocked);
  * D9 (teacher) BLOCKED by the owner: a teacher recording needs a trustworthy CAPTURE timestamp >= the approval time of the CURRENT staff policy; none exists (registration/upload time is not accepted), so training_teacher_capture_time() returns NULL and every teacher recording is excluded from training (dataset member / lock);
  * P1        training_consents_guard checks source type, existence and OWNERSHIP before handling any status (also `withdrawn` / `declined`);
  * D11       consent status `declined` (append-only, distinct from not-consented / granted / withdrawn);
  * D10       separate STAFF consent (table + policy audience `staff`); a teacher-task recording needs it;
  * G3        a dataset version cannot be LOCKED while a member is withdrawn / expired / without an effective consent;
  * D1        sample status `audio_deleted` + append-only `training_audio_deletions` (retention 24 months / erasure request);
  * D3        append-only `training_dataset_version_replacements` (locked versions stay immutable and are superseded by a new draft).
Nothing existing is updated or deleted. Parent: p7l2h4j6e8g0. Downgrade refuses while any new row exists (evidence is never removed by Alembic); enum values added here cannot be removed by PostgreSQL and stay.
"""
import importlib.util
from pathlib import Path
from typing import Sequence, Union

from alembic import op

revision: str = "q8m3i5k7f9h1"
down_revision: Union[str, None] = "p7l2h4j6e8g0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ENUMS = [
    "ALTER TYPE training_consent_status ADD VALUE IF NOT EXISTS 'declined'",
    "ALTER TYPE training_sample_status ADD VALUE IF NOT EXISTS 'audio_deleted'",
]

TABLES = [
    """CREATE TABLE training_consent_policy_versions (
  audience varchar(8) NOT NULL,
  version varchar(50) NOT NULL,
  title varchar(255) NOT NULL,
  body text NOT NULL,
  text_sha256 varchar(64) NOT NULL,
  status varchar(10) NOT NULL DEFAULT 'draft',
  created_by uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  created_at timestamptz NOT NULL DEFAULT now(),
  approved_by uuid REFERENCES users(id) ON DELETE RESTRICT,
  approved_at timestamptz,
  approval_reason text,
  legal_review_reference text,
  superseded_at timestamptz,
  revoked_by uuid REFERENCES users(id) ON DELETE RESTRICT,
  revoked_at timestamptz,
  revoke_reason text,
  PRIMARY KEY (audience, version),
  CONSTRAINT ck_policy_audience CHECK (audience IN ('student', 'staff')),
  CONSTRAINT ck_policy_status CHECK (status IN ('draft', 'approved', 'superseded', 'revoked')),
  CONSTRAINT ck_policy_sha_len CHECK (char_length(text_sha256) = 64)
)""",
    "CREATE UNIQUE INDEX uq_training_policy_one_approved ON training_consent_policy_versions (audience) WHERE status = 'approved'",
    """CREATE TABLE training_consent_policy_events (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  ts timestamptz NOT NULL DEFAULT now(),
  audience varchar(8) NOT NULL,
  version varchar(50) NOT NULL,
  event_type varchar(20) NOT NULL,
  actor_user_id uuid,
  detail jsonb NOT NULL DEFAULT '{}'::jsonb
)""",
    "CREATE INDEX ix_training_policy_events_version ON training_consent_policy_events (audience, version, id)",
    """CREATE TABLE training_adult_attestations (
  seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  status varchar(8) NOT NULL,
  basis varchar(40) NOT NULL,
  note text,
  set_by uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_adult_status CHECK (status IN ('adult', 'minor', 'unknown')),
  CONSTRAINT ck_adult_basis CHECK (char_length(trim(basis)) > 0)
)""",
    "CREATE INDEX ix_training_adult_user ON training_adult_attestations (user_id, seq)",
    """CREATE TABLE training_staff_consents (
  seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  policy_version varchar(50) NOT NULL,
  policy_text_sha256 varchar(64) NOT NULL,
  status training_consent_status NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
)""",
    "CREATE INDEX ix_training_staff_consent_user ON training_staff_consents (user_id, seq)",
    """CREATE TABLE training_audio_deletions (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  sample_id uuid NOT NULL REFERENCES training_samples(id) ON DELETE RESTRICT,
  audio_ref text NOT NULL,
  audio_sha256 varchar(64) NOT NULL,
  reason varchar(20) NOT NULL,
  outcome varchar(10) NOT NULL,
  detail text,
  actor_user_id uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_audio_deletion_reason CHECK (reason IN ('retention', 'erasure_request')),
  CONSTRAINT ck_audio_deletion_outcome CHECK (outcome IN ('deleted', 'missing', 'failed'))
)""",
    "CREATE INDEX ix_training_audio_deletions_sample ON training_audio_deletions (sample_id, id)",
    """CREATE TABLE training_dataset_version_replacements (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  old_version_id uuid NOT NULL REFERENCES training_dataset_versions(id) ON DELETE RESTRICT,
  new_version_id uuid NOT NULL REFERENCES training_dataset_versions(id) ON DELETE RESTRICT,
  reason varchar(40) NOT NULL,
  blockers jsonb NOT NULL DEFAULT '[]'::jsonb,
  created_by uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_training_replacement_new UNIQUE (new_version_id)
)""",
]

APPEND_ONLY_TABLES = ["training_consent_policy_events", "training_adult_attestations", "training_staff_consents",
                      "training_audio_deletions", "training_dataset_version_replacements"]

FUNCS = [
    # --- effectiveness helpers (single definition used by every guard)
    """CREATE OR REPLACE FUNCTION training_student_consent_effective(rec uuid) RETURNS boolean AS $$
  SELECT COALESCE((
    SELECT l.status = 'granted' AND EXISTS (SELECT 1 FROM training_consent_policy_versions p
                                           WHERE p.audience = 'student' AND p.status = 'approved' AND p.version = l.policy_version
                                             AND p.text_sha256 = l.policy_text_sha256)
           -- D6, re-checked at EVERY use (queue, claim, access, dataset member, lock): the latest attestation of the consenting account must still be `adult`
           AND COALESCE((SELECT a.status FROM training_adult_attestations a WHERE a.user_id = l.user_id ORDER BY a.seq DESC LIMIT 1), 'unknown') = 'adult'
    FROM (SELECT status, user_id, policy_version, policy_text_sha256 FROM training_consents
          WHERE source_record_type = 'speaking_submission' AND source_record_id = rec ORDER BY seq DESC LIMIT 1) l
  ), false)
$$ LANGUAGE sql STABLE""",
    """CREATE OR REPLACE FUNCTION training_staff_consent_effective(uid uuid) RETURNS boolean AS $$
  SELECT COALESCE((
    SELECT l.status = 'granted' AND EXISTS (SELECT 1 FROM training_consent_policy_versions p
                                           WHERE p.audience = 'staff' AND p.status = 'approved' AND p.version = l.policy_version
                                             AND p.text_sha256 = l.policy_text_sha256)
    FROM (SELECT status, policy_version, policy_text_sha256 FROM training_staff_consents
          WHERE user_id = uid ORDER BY seq DESC LIMIT 1) l
  ), false)
  AND COALESCE((SELECT a.status FROM training_adult_attestations a WHERE a.user_id = uid ORDER BY a.seq DESC LIMIT 1), 'unknown') = 'adult'
$$ LANGUAGE sql STABLE""",
    # D9 for teacher recordings -- BLOCKED (owner decision 2026-11-15): the registration/upload time is NOT accepted as the capture time, and no trustworthy CAPTURE timestamp exists.
    # This stub is the single place a future, separately approved capture-timestamp design plugs in; until then it returns NULL, so every teacher recording fails closed.
    """CREATE OR REPLACE FUNCTION training_teacher_capture_time(smp uuid) RETURNS timestamptz AS $$
  SELECT NULL::timestamptz
$$ LANGUAGE sql STABLE""",
    """CREATE OR REPLACE FUNCTION training_staff_recording_effective(uid uuid, captured_at timestamptz) RETURNS boolean AS $$
  SELECT training_staff_consent_effective(uid)
     AND COALESCE(captured_at >= (SELECT p.approved_at FROM training_consent_policy_versions p
                                  WHERE p.audience = 'staff' AND p.status = 'approved' LIMIT 1), false)
$$ LANGUAGE sql STABLE""",
    # --- policy versions: immutable approved text, forward-only lifecycle, no delete
    """CREATE OR REPLACE FUNCTION training_policy_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'training_consent_policy_versions rows cannot be deleted' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.text_sha256 IS DISTINCT FROM encode(sha256(convert_to(NEW.body, 'UTF8')), 'hex') THEN
    RAISE EXCEPTION 'policy text_sha256 must be the SHA-256 of the exact text' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'draft' THEN
      RAISE EXCEPTION 'a policy version is created as draft' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.status IN ('superseded', 'revoked') THEN
    RAISE EXCEPTION 'a % policy version is final', OLD.status USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.audience IS DISTINCT FROM OLD.audience OR NEW.version IS DISTINCT FROM OLD.version
     OR NEW.created_by IS DISTINCT FROM OLD.created_by OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'policy identity columns are immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.status = 'approved' AND (NEW.body IS DISTINCT FROM OLD.body OR NEW.title IS DISTINCT FROM OLD.title
                                   OR NEW.text_sha256 IS DISTINCT FROM OLD.text_sha256
                                   OR NEW.approved_by IS DISTINCT FROM OLD.approved_by OR NEW.approved_at IS DISTINCT FROM OLD.approved_at
                                   OR NEW.approval_reason IS DISTINCT FROM OLD.approval_reason
                                   OR NEW.legal_review_reference IS DISTINCT FROM OLD.legal_review_reference) THEN
    RAISE EXCEPTION 'an approved policy text and its approval record are immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status THEN
    IF OLD.status = 'draft' AND NEW.status = 'approved' THEN
      IF NEW.approved_by IS NULL OR NEW.approved_at IS NULL OR NEW.approval_reason IS NULL OR char_length(trim(NEW.approval_reason)) = 0 THEN
        RAISE EXCEPTION 'approval needs the approving user, the time and a reason' USING ERRCODE = 'integrity_constraint_violation';
      END IF;
      IF NEW.legal_review_reference IS NULL OR char_length(trim(NEW.legal_review_reference)) = 0 THEN
        RAISE EXCEPTION 'approval needs a legal/privacy review reference (D7)' USING ERRCODE = 'integrity_constraint_violation';
      END IF;
      IF NEW.body ~ '\\[\\[[A-Z_]*REQUIRED\\]\\]' THEN
        RAISE EXCEPTION 'the policy text still contains a required placeholder (BLOCKED FOR ACTIVATION)' USING ERRCODE = 'integrity_constraint_violation';
      END IF;
      UPDATE training_consent_policy_versions SET status = 'superseded', superseded_at = now()
        WHERE audience = NEW.audience AND status = 'approved' AND version <> NEW.version;
    ELSIF OLD.status = 'approved' AND NEW.status = 'revoked' THEN
      IF NEW.revoked_by IS NULL OR NEW.revoked_at IS NULL OR NEW.revoke_reason IS NULL OR char_length(trim(NEW.revoke_reason)) = 0 THEN
        RAISE EXCEPTION 'revocation needs the user, the time and a reason' USING ERRCODE = 'integrity_constraint_violation';
      END IF;
    ELSIF OLD.status = 'draft' AND NEW.status = 'revoked' THEN
      IF NEW.revoked_by IS NULL OR NEW.revoked_at IS NULL OR NEW.revoke_reason IS NULL OR char_length(trim(NEW.revoke_reason)) = 0 THEN
        RAISE EXCEPTION 'discarding a draft needs the user, the time and a reason' USING ERRCODE = 'integrity_constraint_violation';
      END IF;
    ELSIF OLD.status = 'approved' AND NEW.status = 'superseded' THEN
      NULL;
    ELSE
      RAISE EXCEPTION 'illegal policy transition % -> %', OLD.status, NEW.status USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql""",
    """CREATE OR REPLACE FUNCTION training_policy_event() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO training_consent_policy_events (audience, version, event_type, actor_user_id, detail)
      VALUES (NEW.audience, NEW.version, 'created', NEW.created_by, jsonb_build_object('text_sha256', NEW.text_sha256));
  ELSIF NEW.status IS DISTINCT FROM OLD.status THEN
    INSERT INTO training_consent_policy_events (audience, version, event_type, actor_user_id, detail)
      VALUES (NEW.audience, NEW.version, NEW.status,
              CASE NEW.status WHEN 'approved' THEN NEW.approved_by WHEN 'revoked' THEN NEW.revoked_by ELSE NULL END,
              jsonb_build_object('text_sha256', NEW.text_sha256, 'from', OLD.status,
                                 'reason', CASE NEW.status WHEN 'approved' THEN NEW.approval_reason WHEN 'revoked' THEN NEW.revoke_reason ELSE NULL END,
                                 'legal_review_reference', CASE NEW.status WHEN 'approved' THEN NEW.legal_review_reference ELSE NULL END));
  ELSIF NEW.body IS DISTINCT FROM OLD.body OR NEW.title IS DISTINCT FROM OLD.title THEN
    INSERT INTO training_consent_policy_events (audience, version, event_type, actor_user_id, detail)
      VALUES (NEW.audience, NEW.version, 'draft_edited', NULL, jsonb_build_object('text_sha256', NEW.text_sha256));
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public""",
    # --- student consent: owner, adult, current approved policy + hash, recording made after approval
    """CREATE OR REPLACE FUNCTION training_consents_guard() RETURNS trigger AS $$
DECLARE
  pol training_consent_policy_versions%ROWTYPE;
  sub_user uuid; sub_at timestamptz; att varchar; latest training_consent_status;
BEGIN
  -- P1: the source record must be a known type, exist and belong to NEW.user_id BEFORE any status is handled
  --     (nobody can withdraw or decline on behalf of the owner; the owner's own withdrawal is never blocked by policy/adult/time rules)
  IF NEW.source_record_type IS DISTINCT FROM 'speaking_submission' THEN
    RAISE EXCEPTION 'unsupported consent source type' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT user_id, submitted_at INTO sub_user, sub_at FROM speaking_submissions WHERE id = NEW.source_record_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'the recording does not exist' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF sub_user IS DISTINCT FROM NEW.user_id THEN
    RAISE EXCEPTION 'only the owner of the recording can consent, decline or withdraw' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.status = 'withdrawn' THEN
    RETURN NEW;                                    -- withdrawal by the owner is never blocked
  END IF;
  SELECT status INTO latest FROM training_consents
    WHERE source_record_type = NEW.source_record_type AND source_record_id = NEW.source_record_id ORDER BY seq DESC LIMIT 1;
  IF NEW.status = 'declined' THEN
    IF latest IS NOT NULL AND latest <> 'declined' THEN
      RAISE EXCEPTION 'a recording that was granted or withdrawn cannot be declined' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
  END IF;
  SELECT * INTO pol FROM training_consent_policy_versions
    WHERE audience = 'student' AND version = NEW.policy_version AND status = 'approved';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'consent must be given under the currently approved student policy version' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF pol.text_sha256 IS DISTINCT FROM NEW.policy_text_sha256 THEN
    RAISE EXCEPTION 'consent hash does not match the approved policy text' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF sub_at < pol.approved_at THEN
    RAISE EXCEPTION 'the recording was made before this policy was approved' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT status INTO att FROM training_adult_attestations WHERE user_id = NEW.user_id ORDER BY seq DESC LIMIT 1;
  IF att IS DISTINCT FROM 'adult' THEN
    RAISE EXCEPTION 'the account is not verified as an adult' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql""",
    """CREATE OR REPLACE FUNCTION training_staff_consents_guard() RETURNS trigger AS $$
DECLARE
  pol training_consent_policy_versions%ROWTYPE; r text; att varchar;
BEGIN
  SELECT role::text INTO r FROM users WHERE id = NEW.user_id;
  IF r IS DISTINCT FROM 'teacher' THEN
    RAISE EXCEPTION 'staff consent belongs to a teacher account' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.status = 'granted' THEN
    SELECT * INTO pol FROM training_consent_policy_versions WHERE audience = 'staff' AND version = NEW.policy_version AND status = 'approved';
    IF NOT FOUND OR pol.text_sha256 IS DISTINCT FROM NEW.policy_text_sha256 THEN
      RAISE EXCEPTION 'staff consent must be given under the currently approved staff policy and its exact hash' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    SELECT status INTO att FROM training_adult_attestations WHERE user_id = NEW.user_id ORDER BY seq DESC LIMIT 1;
    IF att IS DISTINCT FROM 'adult' THEN
      RAISE EXCEPTION 'the account is not verified as an adult' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql""",
]

APPEND_ONLY_TRIGGERS = [
    ("trg_policy_events_append_only", "training_consent_policy_events"),
    ("trg_adult_attestations_append_only", "training_adult_attestations"),
    ("trg_staff_consents_append_only", "training_staff_consents"),
    ("trg_audio_deletions_append_only", "training_audio_deletions"),
    ("trg_version_replacements_append_only", "training_dataset_version_replacements"),
]

NEW_TRIGGERS = [
    "CREATE TRIGGER trg_training_policy_guard BEFORE INSERT OR UPDATE OR DELETE ON training_consent_policy_versions FOR EACH ROW EXECUTE FUNCTION training_policy_guard()",
    "CREATE TRIGGER trg_training_policy_event AFTER INSERT OR UPDATE ON training_consent_policy_versions FOR EACH ROW EXECUTE FUNCTION training_policy_event()",
    "CREATE TRIGGER trg_training_consents_guard BEFORE INSERT ON training_consents FOR EACH ROW EXECUTE FUNCTION training_consents_guard()",
    "CREATE TRIGGER trg_training_staff_consents_guard BEFORE INSERT ON training_staff_consents FOR EACH ROW EXECUTE FUNCTION training_staff_consents_guard()",
]


def _old_function(module_file: str, attr: str) -> str:
    spec = importlib.util.spec_from_file_location("_old_" + attr, Path(__file__).with_name(module_file))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return getattr(mod, attr)


def _sub(text: str, old: str, new: str) -> str:
    """Replace `old` by `new`; the old text must occur EXACTLY ONCE (a silent no-op would leave a guard condition unchanged without anyone noticing)."""
    if text.count(old) != 1:
        raise RuntimeError(f"migration q8m3i5k7f9h1: expected exactly one occurrence of the guard fragment, found {text.count(old)}: {old[:80]!r}")
    return text.replace(old, new, 1)


def _sample_guard() -> str:
    s = _old_function("b3e8c1f45d92_add_training_data_core.py", "SAMPLE_GUARD_FN")
    # student insert: the effective consent must be given under the CURRENT approved policy
    s = _sub(s, """      IF consent_status IS DISTINCT FROM 'granted' THEN
        RAISE EXCEPTION 'a student sample requires an effective granted consent for this recording'
          USING ERRCODE = 'integrity_constraint_violation';
      END IF;
    END IF;
    RETURN NEW;""", """      IF consent_status IS DISTINCT FROM 'granted' OR NOT training_student_consent_effective(NEW.source_record_id) THEN
        RAISE EXCEPTION 'a student sample requires an effective granted consent for this recording'
          USING ERRCODE = 'integrity_constraint_violation';
      END IF;
    END IF;
    IF NEW.source_type = 'teacher' AND NOT training_staff_consent_effective(NEW.owner_user_id) THEN
      RAISE EXCEPTION 'a teacher recording requires an effective staff consent' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;""")
    # new terminal-ish status: the audio was deleted (retention / erasure); same entry points as `withdrawn`
    s = _sub(s, "(OLD.status = 'pending_teacher_review' AND NEW.status IN ('pending_admin', 'withdrawn'))",
             "(OLD.status = 'pending_teacher_review' AND NEW.status IN ('pending_admin', 'withdrawn', 'audio_deleted'))")
    s = _sub(s, "(OLD.status = 'pending_admin' AND NEW.status IN ('approved', 'rejected', 'needs_correction', 'withdrawn'))",
             "(OLD.status = 'pending_admin' AND NEW.status IN ('approved', 'rejected', 'needs_correction', 'withdrawn', 'audio_deleted'))")
    s = _sub(s, "(OLD.status = 'needs_correction' AND NEW.status IN ('pending_teacher_review', 'withdrawn'))",
             "(OLD.status = 'needs_correction' AND NEW.status IN ('pending_teacher_review', 'withdrawn', 'audio_deleted'))")
    s = _sub(s, "(OLD.status = 'approved' AND NEW.status = 'withdrawn')",
             "(OLD.status = 'approved' AND NEW.status IN ('withdrawn', 'audio_deleted'))\n      OR (OLD.status = 'withdrawn' AND NEW.status = 'audio_deleted')")
    return s


def _member_guard() -> str:
    s = _old_function("b3e8c1f45d92_add_training_data_core.py", "MEMBER_GUARD_FN")
    s = _sub(s, """    IF consent_status IS DISTINCT FROM 'granted' THEN
      RAISE EXCEPTION 'student sample has no effective consent' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END IF;
  RETURN NEW;""", """    IF consent_status IS DISTINCT FROM 'granted' OR NOT training_student_consent_effective(smp.source_record_id) THEN
      RAISE EXCEPTION 'student sample has no effective consent' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END IF;
  IF smp.source_type = 'teacher' THEN
    IF NOT training_staff_consent_effective(smp.owner_user_id) THEN
      RAISE EXCEPTION 'teacher sample has no effective staff consent' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NOT training_staff_recording_effective(smp.owner_user_id, training_teacher_capture_time(smp.id)) THEN
      RAISE EXCEPTION 'a teacher recording has no trustworthy capture timestamp and is excluded from training (D9 is blocked)' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END IF;
  RETURN NEW;""")
    return s


VERSION_GUARD_FN = """
CREATE OR REPLACE FUNCTION training_versions_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status = 'locked' THEN
      RAISE EXCEPTION 'a locked dataset version cannot be deleted' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'UPDATE' THEN
    IF OLD.status = 'locked' THEN
      RAISE EXCEPTION 'a locked dataset version is immutable' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.status = 'locked' AND (NEW.content_sha256 IS NULL OR COALESCE(NEW.member_count, 0) < 1
                                  OR NEW.locked_at IS NULL) THEN
      RAISE EXCEPTION 'locking requires content hash, members and a lock time' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.status = 'locked' AND EXISTS (
         SELECT 1 FROM training_dataset_members m JOIN training_samples s ON s.id = m.sample_id
         WHERE m.version_id = NEW.id AND (
               s.status <> 'approved'
            OR (s.source_type = 'student' AND NOT training_student_consent_effective(s.source_record_id))
            OR (s.source_type = 'teacher' AND NOT training_staff_recording_effective(s.owner_user_id, training_teacher_capture_time(s.id))))) THEN
      RAISE EXCEPTION 'cannot lock: a member is withdrawn, expired or has no effective consent' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    for stmt in ENUMS:
        op.execute(stmt)
    for stmt in TABLES:
        op.execute(stmt)
    for stmt in FUNCS:
        op.execute(stmt)
    for name, table in APPEND_ONLY_TRIGGERS:
        op.execute(f"CREATE TRIGGER {name} BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION training_append_only()")
    for stmt in NEW_TRIGGERS:
        op.execute(stmt)
    op.execute(_sample_guard())
    op.execute(_member_guard())
    op.execute(VERSION_GUARD_FN)


def downgrade() -> None:
    check = " OR ".join(f"EXISTS (SELECT 1 FROM {t})" for t in
                        ["training_consent_policy_versions", "training_consent_policy_events", "training_adult_attestations", "training_staff_consents",
                         "training_audio_deletions", "training_dataset_version_replacements"])
    op.execute(f"""DO $$ BEGIN
  IF {check} THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of q8m3i5k7f9h1: the consent-governance tables hold evidence. Nothing was changed.';
  END IF;
  IF EXISTS (SELECT 1 FROM training_consents WHERE status::text = 'declined') OR EXISTS (SELECT 1 FROM training_samples WHERE status::text = 'audio_deleted') THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of q8m3i5k7f9h1: rows use the new enum values. Nothing was changed.';
  END IF;
END $$""")
    for stmt in ("DROP TRIGGER IF EXISTS trg_training_consents_guard ON training_consents",):
        op.execute(stmt)
    for t in ("training_dataset_version_replacements", "training_audio_deletions", "training_staff_consents", "training_adult_attestations",
              "training_consent_policy_events", "training_consent_policy_versions"):
        op.execute(f"DROP TABLE {t}")
    for f in ("training_policy_guard()", "training_policy_event()", "training_consents_guard()", "training_staff_consents_guard()",
              "training_student_consent_effective(uuid)", "training_staff_recording_effective(uuid, timestamptz)", "training_teacher_capture_time(uuid)", "training_staff_consent_effective(uuid)"):
        op.execute(f"DROP FUNCTION IF EXISTS {f}")
    op.execute(_old_function("b3e8c1f45d92_add_training_data_core.py", "SAMPLE_GUARD_FN"))
    op.execute(_old_function("b3e8c1f45d92_add_training_data_core.py", "MEMBER_GUARD_FN"))
    op.execute(_old_function("b3e8c1f45d92_add_training_data_core.py", "VERSION_GUARD_FN"))
