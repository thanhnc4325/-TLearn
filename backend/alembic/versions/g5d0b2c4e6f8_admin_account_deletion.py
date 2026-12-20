"""Admin account deletion (owner decisions D1-D4, 2026-12-07). Additive. No existing table, row, function or trigger is changed.

NOT APPLIED TO DEV (decision D5). Rollout needs a separate owner approval; see
docs/final_acceptance/ADMIN_ACCOUNT_DELETION_IMPLEMENTATION_REPORT_20261207.md section 14.

1. `account_deletion_protections` - the 13 owner-approved accounts (D2) that can never be deleted through this feature. Stored lower-cased and trimmed;
   the lookup normalises the account e-mail the same way, so case or whitespace variants are protected too. APPEND-ONLY (`training_append_only()`):
   the list can only grow, by a later reviewed migration.
2. `admin_account_deletion_events` - APPEND-ONLY audit (D4): operation id, admin actor id, deleted/target account id, outcome, reason code and per-table
   deletion counts. Never an e-mail address, an e-mail hash, a password hash, a token, audio or personal data. `target_user_id` deliberately has no
   foreign key (the row outlives the account). One row per call of the delete function, written in the SAME transaction as the deletion, so a rolled-back
   deletion leaves no row and a row with outcome 'deleted' exists only for a committed deletion.
3. `account_deletion_assess(uuid)` - internal SECURITY DEFINER helper (never granted to tl_app). Decides `eligible | blocked | protected | not_found` with
   the REVIEWED allowlist (D3) written out explicitly. Fail closed:
     * every foreign key that references `users` must be in the reviewed list below (81 at head f4c9a1b3d5e7 + the new audit actor FK), and every foreign
       key that references a table the function deletes from must be in the reviewed child list; ANY other foreign key => `UNKNOWN_DEPENDENCY`;
     * rows in any reviewed non-allowlisted table => blocked (consent, audit, Speaking, capture, gold, AI training, other learning data);
     * owned courses must be empty (no lesson, no enrollment, no learning-analytics row); chat messages must carry no message feedback;
     * the four user-id columns without a foreign key (audit actors) must not reference the account.
   The only dynamic SQL counts rows in the reviewed (table, column) pairs: identifiers come from the constant list inside this function, are matched
   against the catalog first, and are quoted with format('%I'); the account id is passed as a bind parameter.
4. `admin_account_deletion_check(actor, target)` - read-only preview for an ACTIVE admin actor (granted to tl_app by db_roles/30).
5. `admin_delete_user_account(actor, target, confirm_email, operation_id)` - deletes AT MOST ONE account per call (granted to tl_app by db_roles/30):
   locks the account row, its courses, chat sessions and chat messages (FOR UPDATE, fixed order users -> courses -> chat_sessions -> chat_messages), re-runs
   the assessment inside the transaction, requires the exact e-mail, deletes only the allowlisted rows with explicit statements, checks every row count
   against the assessment (any difference => exception => the whole transaction rolls back), deletes the user row, writes the audit row.
   Idempotent per operation id (a replay returns the recorded outcome).

The functions are created here by the migration role; db_roles/20 then gives them to the dedicated NOLOGIN role `tl_account_deleter` (created by
db_roles/10) and db_roles/30 grants that role the minimal table privileges and tl_app EXECUTE on functions 4 and 5 only. Until 20/30 have run nobody but
the owner can execute them (EXECUTE is revoked from PUBLIC below). tl_app never receives DELETE on any table.

Downgrade refuses to run while `admin_account_deletion_events` holds any row (audit history is never dropped silently); otherwise it drops exactly the
objects created here. Parent: f4c9a1b3d5e7."""
from typing import Sequence, Union

from alembic import op

revision: str = "g5d0b2c4e6f8"
down_revision: Union[str, None] = "f4c9a1b3d5e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# D2 (owner-approved 2026-12-07): exactly these 13 accounts. Verified to exist exactly once each on DEV (read-only, 2026-12-07) before seeding.
PROTECTED_ACCOUNTS: tuple[tuple[str, str], ...] = (
    ("student@tlearn.edu.vn", "owner_designated"),
    ("admin@tlearn.edu.vn", "owner_designated"),
    ("teacher@tlearn.com", "owner_designated"),
    ("thanh@tlearn.com", "owner_designated"),
    ("r16.student@example.com", "uat"),
    ("r16.student2@example.com", "uat"),
    ("r16.teacher@example.com", "uat"),
    ("r16.teacher2@example.com", "uat"),
    ("r16.admin@example.com", "uat"),
    ("m41.teacher@example.com", "handover_demo"),
    ("m41.student@example.com", "handover_demo"),
    ("alex.nguyen@tlearn.edu.vn", "seed_demo"),
    ("dr.sarah.jenkins@tlearn.edu.vn", "seed_demo"),
)

# Reviewed foreign keys that reference users(id): (table, column, confdeltype, classification). confdeltype: c=CASCADE r=RESTRICT n=SET NULL.
# classification ALLOW = deleted explicitly by the function (D3); anything else = blocker category (rows present => deletion blocked).
REVIEWED_USER_FKS: tuple[tuple[str, str, str, str], ...] = (
    # D3 allowlist
    ("enrollments", "user_id", "c", "ALLOW"),
    ("progress", "user_id", "c", "ALLOW"),
    ("chat_sessions", "user_id", "c", "ALLOW"),
    ("student_notes", "user_id", "c", "ALLOW"),
    ("support_requests", "user_id", "c", "ALLOW"),
    ("password_reset_tokens", "user_id", "c", "ALLOW"),
    ("courses", "teacher_id", "c", "ALLOW"),
    # consent
    ("user_consents", "user_id", "r", "CONSENT_RECORDS"),
    ("training_consents", "user_id", "r", "CONSENT_RECORDS"),
    ("training_staff_consents", "user_id", "r", "CONSENT_RECORDS"),
    ("training_participation", "user_id", "r", "CONSENT_RECORDS"),
    ("training_adult_attestations", "user_id", "r", "CONSENT_RECORDS"),
    ("training_adult_attestations", "set_by", "r", "CONSENT_RECORDS"),
    ("training_consent_policy_versions", "approved_by", "r", "CONSENT_RECORDS"),
    ("training_consent_policy_versions", "created_by", "r", "CONSENT_RECORDS"),
    ("training_consent_policy_versions", "revoked_by", "r", "CONSENT_RECORDS"),
    # append-only audit
    ("auth_security_events", "user_id", "r", "AUDIT_RECORDS"),
    ("ai_center_audit_events", "actor_user_id", "r", "AUDIT_RECORDS"),
    ("ai_model_status_events", "actor_user_id", "n", "AUDIT_RECORDS"),
    ("ai_daily_limit_settings", "changed_by", "r", "AUDIT_RECORDS"),
    ("training_claim_events", "actor_user_id", "r", "AUDIT_RECORDS"),
    ("training_claim_events", "teacher_user_id", "r", "AUDIT_RECORDS"),
    ("training_submission_events", "actor_user_id", "r", "AUDIT_RECORDS"),
    ("training_gold_config_decisions", "actor_user_id", "r", "AUDIT_RECORDS"),
    ("admin_account_deletion_events", "actor_user_id", "r", "AUDIT_RECORDS"),
    # capture (D9)
    ("capture_sessions", "user_id", "r", "CAPTURE_RECORDS"),
    ("capture_proofs", "user_id", "r", "CAPTURE_RECORDS"),
    ("capture_finishes", "user_id", "r", "CAPTURE_RECORDS"),
    # Speaking (sessions/turns, submissions, recordings, evaluations, shares)
    ("speaking_sessions", "user_id", "c", "SPEAKING_RECORDS"),
    ("speaking_submissions", "user_id", "c", "SPEAKING_RECORDS"),
    ("speaking_evaluation_runs", "user_id", "n", "SPEAKING_RECORDS"),
    ("speaking_submission_shares", "student_id", "r", "SPEAKING_RECORDS"),
    ("speaking_submission_shares", "teacher_id", "r", "SPEAKING_RECORDS"),
    # assignment submissions (audio + grading results)
    ("submissions", "user_id", "c", "SUBMISSION_RECORDS"),
    # synthetic gold
    ("synthetic_gold_annotations", "annotator_user_id", "r", "SYNTHETIC_GOLD_RECORDS"),
    ("synthetic_gold_annotator_registry", "declared_by", "r", "SYNTHETIC_GOLD_RECORDS"),
    ("synthetic_gold_annotator_registry", "user_id", "r", "SYNTHETIC_GOLD_RECORDS"),
    ("synthetic_gold_assignments", "assigned_by", "r", "SYNTHETIC_GOLD_RECORDS"),
    ("synthetic_gold_assignments", "teacher_id", "r", "SYNTHETIC_GOLD_RECORDS"),
    ("synthetic_gold_audit", "actor_user_id", "r", "SYNTHETIC_GOLD_RECORDS"),
    ("synthetic_gold_dataset_versions", "created_by", "r", "SYNTHETIC_GOLD_RECORDS"),
    ("synthetic_gold_dataset_versions", "locked_by", "r", "SYNTHETIC_GOLD_RECORDS"),
    ("synthetic_gold_guide_acks", "user_id", "r", "SYNTHETIC_GOLD_RECORDS"),
    ("synthetic_gold_items", "approved_by", "r", "SYNTHETIC_GOLD_RECORDS"),
    ("synthetic_gold_items", "created_by", "r", "SYNTHETIC_GOLD_RECORDS"),
    ("synthetic_gold_skips", "teacher_id", "r", "SYNTHETIC_GOLD_RECORDS"),
    # AI training, datasets and model lineage
    ("ai_dataset_versions", "created_by", "n", "AI_TRAINING_RECORDS"),
    ("ai_datasets", "created_by", "n", "AI_TRAINING_RECORDS"),
    ("ai_evaluation_requests", "requested_by", "r", "AI_TRAINING_RECORDS"),
    ("ai_evaluation_runs", "evaluator_user_id", "n", "AI_TRAINING_RECORDS"),
    ("ai_model_task_bindings", "created_by", "n", "AI_TRAINING_RECORDS"),
    ("ai_model_task_bindings", "deactivated_by", "n", "AI_TRAINING_RECORDS"),
    ("ai_model_task_configs", "updated_by", "n", "AI_TRAINING_RECORDS"),
    ("ai_model_versions", "approved_by", "n", "AI_TRAINING_RECORDS"),
    ("ai_model_versions", "registered_by", "n", "AI_TRAINING_RECORDS"),
    ("ai_models", "created_by", "n", "AI_TRAINING_RECORDS"),
    ("ai_training_jobs", "requested_by", "n", "AI_TRAINING_RECORDS"),
    ("ai_training_resume_requests", "requested_by", "r", "AI_TRAINING_RECORDS"),
    ("external_dataset_imports", "created_by", "r", "AI_TRAINING_RECORDS"),
    ("external_dataset_imports", "reviewed_by", "r", "AI_TRAINING_RECORDS"),
    ("teacher_training_assignments", "assigned_by", "r", "AI_TRAINING_RECORDS"),
    ("teacher_training_assignments", "teacher_user_id", "r", "AI_TRAINING_RECORDS"),
    ("teacher_training_tasks", "created_by", "r", "AI_TRAINING_RECORDS"),
    ("training_ai_reveals", "user_id", "r", "AI_TRAINING_RECORDS"),
    ("training_benchmark_exclusions", "created_by", "n", "AI_TRAINING_RECORDS"),
    ("training_dataset_version_replacements", "created_by", "r", "AI_TRAINING_RECORDS"),
    ("training_dataset_versions", "created_by", "n", "AI_TRAINING_RECORDS"),
    ("training_dataset_versions", "locked_by", "n", "AI_TRAINING_RECORDS"),
    ("training_datasets", "created_by", "n", "AI_TRAINING_RECORDS"),
    ("training_gold_review_configs", "created_by", "r", "AI_TRAINING_RECORDS"),
    ("training_machine_transcripts", "created_by", "r", "AI_TRAINING_RECORDS"),
    ("training_review_claims", "released_by", "r", "AI_TRAINING_RECORDS"),
    ("training_review_claims", "teacher_user_id", "r", "AI_TRAINING_RECORDS"),
    ("training_sample_adjudications", "adjudicator_user_id", "r", "AI_TRAINING_RECORDS"),
    ("training_sample_annotations", "author_user_id", "r", "AI_TRAINING_RECORDS"),
    ("training_sample_reviews", "reviewer_user_id", "r", "AI_TRAINING_RECORDS"),
    ("training_sample_revisions", "author_user_id", "r", "AI_TRAINING_RECORDS"),
    ("training_samples", "owner_user_id", "r", "AI_TRAINING_RECORDS"),
    # other learning data outside the allowlist
    ("learning_analytics", "user_id", "c", "OTHER_LEARNING_DATA"),
    ("message_feedback", "user_id", "c", "OTHER_LEARNING_DATA"),
    ("slide_annotations", "user_id", "c", "OTHER_LEARNING_DATA"),
    ("slide_page_feedback", "user_id", "c", "OTHER_LEARNING_DATA"),
)

# Reviewed foreign keys that reference the tables the function deletes from (parent, child table, child column, confdeltype).
REVIEWED_CHILD_FKS: tuple[tuple[str, str, str, str], ...] = (
    ("courses", "enrollments", "course_id", "c"),
    ("courses", "learning_analytics", "course_id", "c"),
    ("courses", "lessons", "course_id", "c"),
    ("chat_sessions", "chat_messages", "session_id", "c"),
    ("chat_messages", "message_feedback", "message_id", "c"),
)
DELETED_TABLES: tuple[str, ...] = (
    "users", "enrollments", "progress", "chat_sessions", "chat_messages", "student_notes", "support_requests", "password_reset_tokens", "courses",
)


def _values(rows: tuple[tuple[str, ...], ...]) -> str:
    for row in rows:
        for v in row:
            assert v.replace("_", "").replace(".", "").replace("@", "").isalnum(), v   # constants only; nothing user-supplied reaches this SQL
    return ",\n      ".join("(" + ", ".join(f"'{v}'" for v in row) + ")" for row in rows)


_DELETED_LIST = ", ".join(f"'{t}'" for t in DELETED_TABLES)

ASSESS_FN = f"""
CREATE FUNCTION public.account_deletion_assess(p_target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
DECLARE
  v_role text; v_email text; v_unknown text[]; r record; n bigint;
  v_allowed jsonb; v_blocked jsonb := '{{}}'::jsonb; v_reason text;
BEGIN
  IF p_target IS NULL THEN RAISE EXCEPTION 'ACCOUNT_DELETION_INVALID_ARGUMENT' USING ERRCODE = '22004'; END IF;
  SELECT u.role::text, u.email INTO v_role, v_email FROM public.users u WHERE u.id = p_target;
  IF NOT FOUND THEN RETURN jsonb_build_object('status', 'not_found', 'reason_code', 'NOT_FOUND'); END IF;
  IF v_role = 'admin' THEN RETURN jsonb_build_object('status', 'blocked', 'reason_code', 'ADMIN_ACCOUNT', 'role', v_role); END IF;
  IF EXISTS (SELECT 1 FROM public.account_deletion_protections p WHERE p.email_normalized = lower(btrim(v_email))) THEN
    RETURN jsonb_build_object('status', 'protected', 'reason_code', 'PROTECTED', 'role', v_role);
  END IF;

  -- Fail-closed schema gate: every FK to users, and every FK to a table this feature deletes from, must be a reviewed one.
  WITH reviewed_user(tbl, col, rule, cls) AS (VALUES
      {_values(REVIEWED_USER_FKS)}),
  reviewed_child(parent, tbl, col, rule) AS (VALUES
      {_values(REVIEWED_CHILD_FKS)}),
  fk AS (
    SELECT c.conname, pn.nspname AS parent_schema, pc.relname AS parent, cn.nspname AS child_schema, cc.relname AS tbl,
           a.attname AS col, c.confdeltype::text AS rule, cardinality(c.conkey) AS ncols
      FROM pg_catalog.pg_constraint c
      JOIN pg_catalog.pg_class pc ON pc.oid = c.confrelid JOIN pg_catalog.pg_namespace pn ON pn.oid = pc.relnamespace
      JOIN pg_catalog.pg_class cc ON cc.oid = c.conrelid  JOIN pg_catalog.pg_namespace cn ON cn.oid = cc.relnamespace
      JOIN pg_catalog.pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
     WHERE c.contype = 'f' AND pn.nspname = 'public' AND pc.relname IN ({_DELETED_LIST}))
  SELECT array_agg(DISTINCT fk.child_schema || '.' || fk.tbl || '.' || fk.col ORDER BY fk.child_schema || '.' || fk.tbl || '.' || fk.col) INTO v_unknown
    FROM fk
   WHERE fk.ncols <> 1 OR fk.child_schema <> 'public'
      OR (fk.parent = 'users' AND NOT EXISTS (SELECT 1 FROM reviewed_user rv WHERE rv.tbl = fk.tbl AND rv.col = fk.col AND rv.rule = fk.rule))
      OR (fk.parent <> 'users' AND NOT EXISTS (SELECT 1 FROM reviewed_child rv WHERE rv.parent = fk.parent AND rv.tbl = fk.tbl AND rv.col = fk.col AND rv.rule = fk.rule));
  IF v_unknown IS NOT NULL THEN
    RETURN jsonb_build_object('status', 'blocked', 'reason_code', 'UNKNOWN_DEPENDENCY', 'role', v_role, 'unknown_dependencies', to_jsonb(v_unknown),
                              'blocked_counts', jsonb_build_object('UNKNOWN_DEPENDENCY', cardinality(v_unknown)));
  END IF;

  -- Blockers: rows in every reviewed, non-allowlisted (table, column). Identifiers: constants above, present in the catalog, quoted with %I.
  FOR r IN
    WITH reviewed_user(tbl, col, rule, cls) AS (VALUES
      {_values(REVIEWED_USER_FKS)})
    SELECT ru.tbl, ru.col, ru.cls FROM reviewed_user ru
     WHERE ru.cls <> 'ALLOW'
       AND EXISTS (SELECT 1 FROM pg_catalog.pg_constraint c JOIN pg_catalog.pg_class cc ON cc.oid = c.conrelid
                     JOIN pg_catalog.pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
                    WHERE c.contype = 'f' AND c.confrelid = 'public.users'::regclass AND cc.relnamespace = 'public'::regnamespace
                      AND cc.relname = ru.tbl AND a.attname = ru.col)
     ORDER BY ru.cls, ru.tbl, ru.col
  LOOP
    EXECUTE format('SELECT count(*) FROM public.%I WHERE %I = $1', r.tbl, r.col) INTO n USING p_target;
    IF n > 0 THEN v_blocked := jsonb_set(v_blocked, ARRAY[r.cls], to_jsonb(coalesce((v_blocked ->> r.cls)::bigint, 0) + n)); END IF;
  END LOOP;

  -- Audit actor columns that have no foreign key.
  n := (SELECT count(*) FROM public.ai_bootstrap_authorizations x WHERE x.consumed_actor = p_target)
     + (SELECT count(*) FROM public.ai_model_audit_logs x WHERE x.actor_user_id = p_target)
     + (SELECT count(*) FROM public.training_audio_deletions x WHERE x.actor_user_id = p_target)
     + (SELECT count(*) FROM public.training_consent_policy_events x WHERE x.actor_user_id = p_target);
  IF n > 0 THEN v_blocked := jsonb_set(v_blocked, ARRAY['AUDIT_RECORDS'], to_jsonb(coalesce((v_blocked ->> 'AUDIT_RECORDS')::bigint, 0) + n)); END IF;

  -- Owned courses must be empty: no lesson, enrollment (anyone's) or learning-analytics row.
  n := (SELECT count(*) FROM public.lessons l JOIN public.courses c ON c.id = l.course_id WHERE c.teacher_id = p_target)
     + (SELECT count(*) FROM public.enrollments e JOIN public.courses c ON c.id = e.course_id WHERE c.teacher_id = p_target)
     + (SELECT count(*) FROM public.learning_analytics la JOIN public.courses c ON c.id = la.course_id WHERE c.teacher_id = p_target);
  IF n > 0 THEN v_blocked := jsonb_set(v_blocked, ARRAY['NON_EMPTY_COURSE'], to_jsonb(n)); END IF;

  -- Chat messages must carry no feedback row (anyone's): it is outside the allowlist and would cascade.
  n := (SELECT count(*) FROM public.message_feedback f JOIN public.chat_messages m ON m.id = f.message_id
          JOIN public.chat_sessions s ON s.id = m.session_id WHERE s.user_id = p_target);
  IF n > 0 THEN v_blocked := jsonb_set(v_blocked, ARRAY['OTHER_LEARNING_DATA'], to_jsonb(coalesce((v_blocked ->> 'OTHER_LEARNING_DATA')::bigint, 0) + n)); END IF;

  v_allowed := jsonb_build_object(
    'enrollments', (SELECT count(*) FROM public.enrollments x WHERE x.user_id = p_target),
    'progress', (SELECT count(*) FROM public.progress x WHERE x.user_id = p_target),
    'chat_sessions', (SELECT count(*) FROM public.chat_sessions x WHERE x.user_id = p_target),
    'chat_messages', (SELECT count(*) FROM public.chat_messages m JOIN public.chat_sessions s ON s.id = m.session_id WHERE s.user_id = p_target),
    'student_notes', (SELECT count(*) FROM public.student_notes x WHERE x.user_id = p_target),
    'support_requests', (SELECT count(*) FROM public.support_requests x WHERE x.user_id = p_target),
    'password_reset_tokens', (SELECT count(*) FROM public.password_reset_tokens x WHERE x.user_id = p_target),
    'courses', (SELECT count(*) FROM public.courses x WHERE x.teacher_id = p_target));

  IF v_blocked <> '{{}}'::jsonb THEN
    SELECT k INTO v_reason FROM unnest(ARRAY['CONSENT_RECORDS', 'AUDIT_RECORDS', 'CAPTURE_RECORDS', 'SPEAKING_RECORDS', 'SUBMISSION_RECORDS',
                                             'SYNTHETIC_GOLD_RECORDS', 'AI_TRAINING_RECORDS', 'NON_EMPTY_COURSE', 'OTHER_LEARNING_DATA'])
                                     WITH ORDINALITY AS t(k, i) WHERE v_blocked ? k ORDER BY i LIMIT 1;
    RETURN jsonb_build_object('status', 'blocked', 'reason_code', v_reason, 'role', v_role, 'blocked_counts', v_blocked, 'allowed_counts', v_allowed);
  END IF;
  RETURN jsonb_build_object('status', 'eligible', 'reason_code', 'ELIGIBLE', 'role', v_role, 'blocked_counts', '{{}}'::jsonb, 'allowed_counts', v_allowed);
END $fn$
"""

CHECK_FN = """
CREATE FUNCTION public.admin_account_deletion_check(p_actor uuid, p_target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
BEGIN
  IF p_actor IS NULL OR p_target IS NULL THEN RAISE EXCEPTION 'ACCOUNT_DELETION_INVALID_ARGUMENT' USING ERRCODE = '22004'; END IF;
  IF NOT EXISTS (SELECT 1 FROM public.users u WHERE u.id = p_actor AND u.role::text = 'admin' AND u.is_active) THEN
    RAISE EXCEPTION 'ACCOUNT_DELETION_ACTOR_NOT_ADMIN' USING ERRCODE = 'P0001';
  END IF;
  IF p_actor = p_target THEN RETURN jsonb_build_object('status', 'blocked', 'reason_code', 'SELF_DELETE'); END IF;
  RETURN public.account_deletion_assess(p_target);
END $fn$
"""

DELETE_FN = """
CREATE FUNCTION public.admin_delete_user_account(p_actor uuid, p_target uuid, p_confirm_email text, p_operation_id uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
DECLARE
  v_prev record; v_email text; v_assess jsonb; v_allowed jsonb; v_counts jsonb := '{}'::jsonb; n bigint; v_status text; v_reason text;
BEGIN
  IF p_actor IS NULL OR p_target IS NULL OR p_operation_id IS NULL THEN
    RAISE EXCEPTION 'ACCOUNT_DELETION_INVALID_ARGUMENT' USING ERRCODE = '22004';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM public.users u WHERE u.id = p_actor AND u.role::text = 'admin' AND u.is_active) THEN
    RAISE EXCEPTION 'ACCOUNT_DELETION_ACTOR_NOT_ADMIN' USING ERRCODE = 'P0001';
  END IF;

  -- Idempotency: the same operation id returns the recorded outcome (never a second deletion).
  SELECT e.outcome, e.reason_code, e.actor_user_id, e.target_user_id, e.deleted_counts INTO v_prev
    FROM public.admin_account_deletion_events e WHERE e.operation_id = p_operation_id;
  IF FOUND THEN
    IF v_prev.actor_user_id <> p_actor OR v_prev.target_user_id <> p_target THEN
      RAISE EXCEPTION 'ACCOUNT_DELETION_OPERATION_REUSED' USING ERRCODE = 'P0001';
    END IF;
    RETURN jsonb_build_object('status', v_prev.outcome, 'reason_code', v_prev.reason_code, 'operation_id', p_operation_id,
                              'deleted_counts', v_prev.deleted_counts, 'replayed', true);
  END IF;

  IF p_actor = p_target THEN
    v_status := 'rejected'; v_reason := 'SELF_DELETE';
  ELSE
    -- Lock order (fixed): users -> courses -> chat_sessions -> chat_messages. Concurrent inserts that reference these rows wait (KEY SHARE), so the
    -- assessment below cannot be invalidated before COMMIT. lock_timeout bounds the wait.
    SET LOCAL lock_timeout = '5s';
    SELECT u.email INTO v_email FROM public.users u WHERE u.id = p_target FOR UPDATE;
    IF NOT FOUND THEN
      v_status := 'rejected'; v_reason := 'NOT_FOUND';
    ELSE
      PERFORM 1 FROM public.courses c WHERE c.teacher_id = p_target ORDER BY c.id FOR UPDATE;
      PERFORM 1 FROM public.chat_sessions s WHERE s.user_id = p_target ORDER BY s.id FOR UPDATE;
      PERFORM 1 FROM public.chat_messages m WHERE m.session_id IN (SELECT s.id FROM public.chat_sessions s WHERE s.user_id = p_target) ORDER BY m.id FOR UPDATE;
      v_assess := public.account_deletion_assess(p_target);
      v_status := v_assess ->> 'status'; v_reason := v_assess ->> 'reason_code';
      IF v_status = 'eligible' AND (p_confirm_email IS NULL OR btrim(p_confirm_email) IS DISTINCT FROM v_email) THEN
        v_status := 'rejected'; v_reason := 'EMAIL_MISMATCH';
      END IF;
    END IF;
  END IF;

  IF v_status <> 'eligible' THEN
    INSERT INTO public.admin_account_deletion_events (operation_id, actor_user_id, target_user_id, outcome, reason_code)
    VALUES (p_operation_id, p_actor, p_target, v_status, v_reason);
    RETURN jsonb_build_object('status', v_status, 'reason_code', v_reason, 'operation_id', p_operation_id, 'deleted_counts', '{}'::jsonb,
                              'blocked_counts', coalesce(v_assess -> 'blocked_counts', '{}'::jsonb), 'replayed', false);
  END IF;

  -- Explicit deletes of the D3 allowlist only; each count must equal the assessment or the whole transaction is rolled back.
  v_allowed := v_assess -> 'allowed_counts';
  DELETE FROM public.chat_messages m USING public.chat_sessions s WHERE m.session_id = s.id AND s.user_id = p_target;
  GET DIAGNOSTICS n = ROW_COUNT; v_counts := v_counts || jsonb_build_object('chat_messages', n);
  DELETE FROM public.chat_sessions x WHERE x.user_id = p_target;          GET DIAGNOSTICS n = ROW_COUNT; v_counts := v_counts || jsonb_build_object('chat_sessions', n);
  DELETE FROM public.enrollments x WHERE x.user_id = p_target;            GET DIAGNOSTICS n = ROW_COUNT; v_counts := v_counts || jsonb_build_object('enrollments', n);
  DELETE FROM public.progress x WHERE x.user_id = p_target;               GET DIAGNOSTICS n = ROW_COUNT; v_counts := v_counts || jsonb_build_object('progress', n);
  DELETE FROM public.student_notes x WHERE x.user_id = p_target;          GET DIAGNOSTICS n = ROW_COUNT; v_counts := v_counts || jsonb_build_object('student_notes', n);
  DELETE FROM public.support_requests x WHERE x.user_id = p_target;       GET DIAGNOSTICS n = ROW_COUNT; v_counts := v_counts || jsonb_build_object('support_requests', n);
  DELETE FROM public.password_reset_tokens x WHERE x.user_id = p_target;  GET DIAGNOSTICS n = ROW_COUNT; v_counts := v_counts || jsonb_build_object('password_reset_tokens', n);
  DELETE FROM public.courses x WHERE x.teacher_id = p_target;             GET DIAGNOSTICS n = ROW_COUNT; v_counts := v_counts || jsonb_build_object('courses', n);
  IF v_counts IS DISTINCT FROM v_allowed THEN
    RAISE EXCEPTION 'ACCOUNT_DELETION_CONCURRENT_CHANGE' USING ERRCODE = '40001';
  END IF;
  DELETE FROM public.users x WHERE x.id = p_target;
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'ACCOUNT_DELETION_CONCURRENT_CHANGE' USING ERRCODE = '40001'; END IF;
  v_counts := v_counts || jsonb_build_object('users', 1);

  INSERT INTO public.admin_account_deletion_events (operation_id, actor_user_id, target_user_id, outcome, reason_code, deleted_counts)
  VALUES (p_operation_id, p_actor, p_target, 'deleted', 'DELETED', v_counts);
  RETURN jsonb_build_object('status', 'deleted', 'reason_code', 'DELETED', 'operation_id', p_operation_id, 'deleted_counts', v_counts, 'replayed', false);
END $fn$
"""

UP = [
    """CREATE TABLE public.account_deletion_protections (
  email_normalized varchar(320) PRIMARY KEY
    CONSTRAINT ck_account_deletion_protections_normalized CHECK (email_normalized = lower(btrim(email_normalized)) AND email_normalized ~ '^[^@[:space:]]+@[^@[:space:]]+$'),
  reason varchar(32) NOT NULL
    CONSTRAINT ck_account_deletion_protections_reason CHECK (reason IN ('owner_designated', 'uat', 'handover_demo', 'seed_demo')),
  created_at timestamptz NOT NULL DEFAULT now()
)""",
    "INSERT INTO public.account_deletion_protections (email_normalized, reason) VALUES\n  "
    + _values(PROTECTED_ACCOUNTS),
    "CREATE TRIGGER trg_account_deletion_protections_append_only BEFORE UPDATE OR DELETE ON public.account_deletion_protections "
    "FOR EACH ROW EXECUTE FUNCTION public.training_append_only()",
    """CREATE TABLE public.admin_account_deletion_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  operation_id uuid NOT NULL CONSTRAINT uq_admin_account_deletion_events_operation UNIQUE,
  actor_user_id uuid NOT NULL REFERENCES public.users(id) ON DELETE RESTRICT,
  target_user_id uuid NOT NULL,
  outcome varchar(16) NOT NULL
    CONSTRAINT ck_admin_account_deletion_events_outcome CHECK (outcome IN ('deleted', 'blocked', 'protected', 'rejected')),
  reason_code varchar(48) NOT NULL CONSTRAINT ck_admin_account_deletion_events_reason CHECK (reason_code ~ '^[A-Z][A-Z_]{1,47}$'),
  deleted_counts jsonb NOT NULL DEFAULT '{}'::jsonb CONSTRAINT ck_admin_account_deletion_events_counts CHECK (jsonb_typeof(deleted_counts) = 'object'),
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_admin_account_deletion_events_deleted CHECK ((outcome = 'deleted') = (reason_code = 'DELETED')),
  CONSTRAINT ck_admin_account_deletion_events_counts_only_deleted CHECK (outcome = 'deleted' OR deleted_counts = '{}'::jsonb),
  CONSTRAINT ck_admin_account_deletion_events_not_self CHECK (outcome <> 'deleted' OR actor_user_id <> target_user_id)
)""",
    "CREATE INDEX ix_admin_account_deletion_events_target ON public.admin_account_deletion_events (target_user_id, created_at)",
    "CREATE INDEX ix_admin_account_deletion_events_actor ON public.admin_account_deletion_events (actor_user_id, created_at)",
    "CREATE TRIGGER trg_admin_account_deletion_events_append_only BEFORE UPDATE OR DELETE ON public.admin_account_deletion_events "
    "FOR EACH ROW EXECUTE FUNCTION public.training_append_only()",
    ASSESS_FN,
    CHECK_FN,
    DELETE_FN,
    "REVOKE ALL ON FUNCTION public.account_deletion_assess(uuid) FROM PUBLIC",
    "REVOKE ALL ON FUNCTION public.admin_account_deletion_check(uuid, uuid) FROM PUBLIC",
    "REVOKE ALL ON FUNCTION public.admin_delete_user_account(uuid, uuid, text, uuid) FROM PUBLIC",
    "REVOKE ALL ON public.account_deletion_protections FROM PUBLIC",
    "REVOKE ALL ON public.admin_account_deletion_events FROM PUBLIC",
]

DOWN = [
    """DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM public.admin_account_deletion_events) THEN
    RAISE EXCEPTION 'refusing to downgrade g5d0b2c4e6f8: admin_account_deletion_events holds audit history (export and remove it deliberately first)';
  END IF;
END $$""",
    "DROP FUNCTION IF EXISTS public.admin_delete_user_account(uuid, uuid, text, uuid)",
    "DROP FUNCTION IF EXISTS public.admin_account_deletion_check(uuid, uuid)",
    "DROP FUNCTION IF EXISTS public.account_deletion_assess(uuid)",
    "DROP TRIGGER IF EXISTS trg_admin_account_deletion_events_append_only ON public.admin_account_deletion_events",
    "DROP TABLE IF EXISTS public.admin_account_deletion_events",
    "DROP TRIGGER IF EXISTS trg_account_deletion_protections_append_only ON public.account_deletion_protections",
    "DROP TABLE IF EXISTS public.account_deletion_protections",
]


def upgrade() -> None:
    for stmt in UP:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWN:
        op.execute(stmt)
