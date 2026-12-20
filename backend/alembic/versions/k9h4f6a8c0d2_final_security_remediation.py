"""Final security remediation (2026-12-13): separation of duties on training approvals, role enforcement in the database, an append-only
account audit trail, and an owner/policy lock on standing (automatic) participation. PROPOSED - not applied to DEV.

ADDITIVE ONLY. No existing row is read for a decision, changed or deleted.

1. G-04 + G-18  `training_reviews_sod_guard()` BEFORE INSERT on `training_sample_reviews` (append-only history):
     * every review row: the reviewer exists, `is_active` and `account_status = 'active'`;
     * stage `teacher`: the reviewer's CURRENT role is teacher or admin (the service already allows exactly these two);
     * stage `admin`  : the reviewer's CURRENT role is admin (until now only the service layer checked this - G-18), AND the reviewer
       never took part in the sample under ANY role: not its owner, no Teacher review row, no transcript revision, no annotation,
       no AI-result reveal, not one of the two gold reviewers, not the adjudicator (G-04). Checked by the immutable user id
       (= identity principal id), so a later role change or re-login cannot launder a previous contribution.
   The check runs at INSERT of the admin review row, and `training_samples_guard` already requires that row before
   `approved`; so the rule also binds anyone writing SQL directly as `tl_app`.

2. G-06  `account_audit_events` (append-only; UPDATE/DELETE refused by `training_append_only()`, tl_app gets SELECT only via db_roles/30):
     * AFTER INSERT / UPDATE / DELETE trigger on `users` (SECURITY DEFINER, owned by the migration owner) writes one row per change of
       role, is_active, account_status, e-mail (flag only), password (flag only), full name (flag only), creation and deletion;
     * actor, request id, origin and reason come from transaction-local settings the API sets (`tlearn.actor_user_id`,
       `tlearn.request_id`, `tlearn.audit_origin`, `tlearn.audit_reason`); missing -> actor_kind `unattributed` (still recorded);
     * `account_audit_record_refusal(actor, target, action, reason_code, request_id)` (SECURITY DEFINER) records a REFUSED administrative
       action (e.g. demoting the last active admin). Granted to tl_app by db_roles/30 (patched).
   No raw e-mail, password hash, name or IP address is copied into the audit table.

3. G-10  `training_consent_policy_versions.permits_standing_participation boolean NOT NULL DEFAULT false`, frozen once a version is
   approved (policy guard re-created with the extra column in the immutability check). Automatic submission (standing participation)
   is allowed ONLY while the CURRENTLY APPROVED student policy has it true; turning the feature flag on is no longer enough.
   `training_standing_participation_permitted()` returns that value (false when no policy is approved).

Parent: j8g3e5f7b9c1. Downgrade refuses while account_audit_events holds rows or any policy row permits standing participation.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "k9h4f6a8c0d2"
down_revision: Union[str, None] = "j8g3e5f7b9c1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SOD_GUARD = r"""
CREATE OR REPLACE FUNCTION training_reviews_sod_guard() RETURNS trigger LANGUAGE plpgsql AS $fn$
DECLARE u record; smp record;
BEGIN
  SELECT role::text AS role, is_active, account_status::text AS account_status INTO u FROM users WHERE id = NEW.reviewer_user_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'SOD_REVIEWER_UNKNOWN: the reviewer has no login account' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NOT u.is_active OR u.account_status <> 'active' THEN
    RAISE EXCEPTION 'SOD_REVIEWER_INACTIVE: an inactive or not yet activated account cannot review' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.stage = 'teacher' AND u.role NOT IN ('teacher', 'admin') THEN
    RAISE EXCEPTION 'SOD_ROLE: a Teacher-stage review needs a Teacher or Admin account' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.stage = 'admin' THEN
    IF u.role <> 'admin' THEN
      RAISE EXCEPTION 'SOD_ROLE: an Admin decision needs a current Admin account' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    SELECT owner_user_id INTO smp FROM training_samples WHERE id = NEW.sample_id;
    IF smp.owner_user_id = NEW.reviewer_user_id
       OR EXISTS (SELECT 1 FROM training_sample_reviews r WHERE r.sample_id = NEW.sample_id AND r.stage = 'teacher' AND r.reviewer_user_id = NEW.reviewer_user_id)
       OR EXISTS (SELECT 1 FROM training_sample_revisions v WHERE v.sample_id = NEW.sample_id AND v.author_user_id = NEW.reviewer_user_id)
       OR EXISTS (SELECT 1 FROM training_sample_annotations a WHERE a.sample_id = NEW.sample_id AND a.author_user_id = NEW.reviewer_user_id)
       OR EXISTS (SELECT 1 FROM training_ai_reveals x WHERE x.sample_id = NEW.sample_id AND x.user_id = NEW.reviewer_user_id)
       OR EXISTS (SELECT 1 FROM training_gold_evaluations g WHERE g.sample_id = NEW.sample_id AND NEW.reviewer_user_id = ANY(g.reviewer_ids))
       OR EXISTS (SELECT 1 FROM training_sample_adjudications j WHERE j.sample_id = NEW.sample_id AND j.adjudicator_user_id = NEW.reviewer_user_id) THEN
      RAISE EXCEPTION 'SOD_SELF_APPROVAL: an Admin cannot decide on a sample they recorded, reviewed, corrected, annotated or adjudicated'
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END IF;
  RETURN NEW;
END $fn$
"""

AUDIT_TABLE = """
CREATE TABLE account_audit_events (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  occurred_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
  outcome         varchar(8)  NOT NULL,
  actions         text[]      NOT NULL,
  target_user_id  uuid        NOT NULL,
  actor_user_id   uuid,
  actor_kind      varchar(16) NOT NULL,
  actor_role_at_event varchar(16),   -- role of actor_user_id in `users` WHEN the event happened; NULL = no actor, or no such login (forgery is detectable)
  origin          varchar(40),
  request_id      varchar(64),
  reason          varchar(500),
  reason_code     varchar(64),
  before_state    jsonb,
  after_state     jsonb,
  db_user         text        NOT NULL DEFAULT session_user,
  txid            bigint      NOT NULL DEFAULT txid_current(),
  CONSTRAINT ck_account_audit_outcome CHECK (outcome IN ('applied', 'refused')),
  CONSTRAINT ck_account_audit_actor_kind CHECK (actor_kind IN ('user', 'self', 'operator', 'unattributed')),
  CONSTRAINT ck_account_audit_actions CHECK (cardinality(actions) >= 1),
  CONSTRAINT ck_account_audit_refusal CHECK (outcome = 'applied' OR (reason_code IS NOT NULL AND actor_user_id IS NOT NULL))
)
"""

AUDIT_FN = r"""
CREATE OR REPLACE FUNCTION account_audit_users_trigger() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
DECLARE
  acts text[] := ARRAY[]::text[];
  actor_txt text := NULLIF(current_setting('tlearn.actor_user_id', true), '');
  rid text := left(NULLIF(current_setting('tlearn.request_id', true), ''), 64);
  org text := left(NULLIF(current_setting('tlearn.audit_origin', true), ''), 40);
  why text := left(NULLIF(current_setting('tlearn.audit_reason', true), ''), 500);
  actor uuid; kind text; tgt uuid; b jsonb; a jsonb; arole text;
BEGIN
  IF actor_txt ~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$' THEN actor := actor_txt::uuid; END IF;
  IF TG_OP = 'INSERT' THEN
    tgt := NEW.id; acts := ARRAY['account_created'];
    a := jsonb_build_object('role', NEW.role::text, 'is_active', NEW.is_active, 'account_status', NEW.account_status::text);
  ELSIF TG_OP = 'DELETE' THEN
    tgt := OLD.id; acts := ARRAY['account_deleted'];
    b := jsonb_build_object('role', OLD.role::text, 'is_active', OLD.is_active, 'account_status', OLD.account_status::text);
  ELSE
    tgt := NEW.id;
    IF NEW.role IS DISTINCT FROM OLD.role THEN acts := array_append(acts, ('role_changed')::text); END IF;
    IF NEW.is_active IS DISTINCT FROM OLD.is_active THEN acts := array_append(acts, (CASE WHEN NEW.is_active THEN 'account_enabled' ELSE 'account_disabled' END)::text); END IF;
    IF NEW.account_status IS DISTINCT FROM OLD.account_status THEN
      acts := array_append(acts, (CASE WHEN NEW.account_status::text = 'active' THEN 'account_activated' ELSE 'account_status_changed' END)::text); END IF;
    IF NEW.email IS DISTINCT FROM OLD.email THEN acts := array_append(acts, ('email_changed')::text); END IF;
    IF NEW.hashed_password IS DISTINCT FROM OLD.hashed_password THEN acts := array_append(acts, ('password_changed')::text); END IF;
    IF NEW.full_name IS DISTINCT FROM OLD.full_name THEN acts := array_append(acts, ('name_changed')::text); END IF;
    IF cardinality(acts) = 0 THEN RETURN NULL; END IF;        -- e.g. only updated_at / avatar: not an account-governance event
    b := jsonb_build_object('role', OLD.role::text, 'is_active', OLD.is_active, 'account_status', OLD.account_status::text);
    a := jsonb_build_object('role', NEW.role::text, 'is_active', NEW.is_active, 'account_status', NEW.account_status::text);
  END IF;
  kind := CASE WHEN actor IS NOT NULL AND actor = tgt THEN 'self'
               WHEN actor IS NOT NULL THEN 'user'
               WHEN org = 'self_registration' AND TG_OP = 'INSERT' THEN 'self'
               WHEN org LIKE 'operator%' THEN 'operator'
               ELSE 'unattributed' END;
  IF kind = 'self' AND actor IS NULL THEN actor := tgt; END IF;
  -- The database cannot authenticate the actor the application declares; it records what that id IS right now, so an event attributed to a
  -- non-existent id, or to a Student / Teacher id on an admin_api change, stands out (independent review 2026-12-13).
  IF actor IS NOT NULL THEN SELECT u.role::text INTO arole FROM users u WHERE u.id = actor; END IF;
  INSERT INTO account_audit_events (outcome, actions, target_user_id, actor_user_id, actor_kind, actor_role_at_event, origin, request_id, reason, before_state, after_state)
  VALUES ('applied', acts, tgt, actor, kind, arole, org, rid, why, b, a);
  RETURN NULL;
END $fn$
"""

REFUSAL_FN = r"""
CREATE OR REPLACE FUNCTION account_audit_record_refusal(p_actor uuid, p_target uuid, p_action text, p_reason_code text, p_request_id text)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
DECLARE new_id bigint; arole text;
BEGIN
  IF p_actor IS NULL OR p_target IS NULL OR p_action IS NULL OR p_reason_code IS NULL THEN
    RAISE EXCEPTION 'ACCOUNT_AUDIT_REFUSAL_INCOMPLETE' USING ERRCODE = 'invalid_parameter_value';
  END IF;
  IF p_action !~ '^[a-z_]{3,40}$' OR p_reason_code !~ '^[A-Za-z0-9_]{3,64}$' THEN
    RAISE EXCEPTION 'ACCOUNT_AUDIT_REFUSAL_FORMAT' USING ERRCODE = 'invalid_parameter_value';
  END IF;
  -- only an existing Admin can be refused an admin action: anything else is a malformed (or forged) call and records nothing
  SELECT u.role::text INTO arole FROM users u WHERE u.id = p_actor;
  IF arole IS DISTINCT FROM 'admin' THEN
    RAISE EXCEPTION 'ACCOUNT_AUDIT_REFUSAL_ACTOR' USING ERRCODE = 'invalid_parameter_value';
  END IF;
  INSERT INTO account_audit_events (outcome, actions, target_user_id, actor_user_id, actor_kind, actor_role_at_event, origin, request_id, reason_code)
  VALUES ('refused', ARRAY[p_action], p_target, p_actor, 'user', arole, 'admin_api', left(p_request_id, 64), p_reason_code)
  RETURNING id INTO new_id;
  RETURN new_id;
END $fn$
"""

STANDING_FN = r"""
CREATE OR REPLACE FUNCTION training_standing_participation_permitted() RETURNS boolean LANGUAGE sql STABLE AS $fn$
  SELECT COALESCE((SELECT permits_standing_participation FROM training_consent_policy_versions
                    WHERE audience = 'student' AND status = 'approved' ORDER BY approved_at DESC LIMIT 1), false)
$fn$
"""


def _policy_guard_sql(with_column: bool) -> str:
    extra = "\n                                   OR NEW.permits_standing_participation IS DISTINCT FROM OLD.permits_standing_participation" if with_column else ""
    return r"""
CREATE OR REPLACE FUNCTION training_policy_guard() RETURNS trigger LANGUAGE plpgsql AS $function$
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
                                   OR NEW.legal_review_reference IS DISTINCT FROM OLD.legal_review_reference""" + extra + r""") THEN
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
      IF NEW.body ~ '\[\[[A-Z_]*REQUIRED\]\]' THEN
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
$function$
"""


def upgrade() -> None:
    # 1. G-04 / G-18
    op.execute(SOD_GUARD)
    op.execute("CREATE TRIGGER trg_training_reviews_sod_guard BEFORE INSERT ON training_sample_reviews FOR EACH ROW EXECUTE FUNCTION training_reviews_sod_guard()")
    # 2. G-06
    op.execute(AUDIT_TABLE)
    op.execute("CREATE INDEX ix_account_audit_target ON account_audit_events (target_user_id, occurred_at)")
    op.execute("CREATE INDEX ix_account_audit_actor ON account_audit_events (actor_user_id, occurred_at)")
    op.execute("CREATE TRIGGER trg_account_audit_append_only BEFORE UPDATE OR DELETE ON account_audit_events FOR EACH ROW EXECUTE FUNCTION training_append_only()")
    op.execute("REVOKE ALL ON account_audit_events FROM PUBLIC")
    op.execute(AUDIT_FN)
    op.execute("CREATE TRIGGER trg_users_90_account_audit AFTER INSERT OR UPDATE OR DELETE ON users FOR EACH ROW EXECUTE FUNCTION account_audit_users_trigger()")
    op.execute(REFUSAL_FN)
    op.execute("REVOKE ALL ON FUNCTION account_audit_users_trigger() FROM PUBLIC")
    op.execute("REVOKE ALL ON FUNCTION account_audit_record_refusal(uuid, uuid, text, text, text) FROM PUBLIC")
    # 3. G-10
    op.execute("ALTER TABLE training_consent_policy_versions ADD COLUMN permits_standing_participation boolean NOT NULL DEFAULT false")
    op.execute(_policy_guard_sql(with_column=True))
    op.execute(STANDING_FN)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM account_audit_events) THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of k9h4f6a8c0d2: account_audit_events holds audit evidence. Nothing was changed.';
  END IF;
  IF EXISTS (SELECT 1 FROM training_consent_policy_versions WHERE permits_standing_participation) THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of k9h4f6a8c0d2: a policy version permits standing participation. Nothing was changed.';
  END IF;
END $$""")
    op.execute("DROP FUNCTION training_standing_participation_permitted()")
    op.execute(_policy_guard_sql(with_column=False))
    op.execute("ALTER TABLE training_consent_policy_versions DROP COLUMN permits_standing_participation")
    op.execute("DROP FUNCTION account_audit_record_refusal(uuid, uuid, text, text, text)")
    op.execute("DROP TRIGGER trg_users_90_account_audit ON users")
    op.execute("DROP FUNCTION account_audit_users_trigger()")
    op.execute("DROP TABLE account_audit_events")
    op.execute("DROP TRIGGER trg_training_reviews_sod_guard ON training_sample_reviews")
    op.execute("DROP FUNCTION training_reviews_sod_guard()")
