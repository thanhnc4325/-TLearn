-- TLearn least-privilege policy for the application role tl_app (Day 5M, decision D3). Idempotent. Run as a superuser or tl_owner on ONE database, AFTER the
-- migrations and AFTER 20_ownership_and_schema.sql. Never run by Day 5M on a real database.
--
-- RUN AS A SUPERUSER (ALTER DEFAULT PRIVILEGES FOR ROLE tl_migrator needs it; tl_owner and tl_migrator cannot do that).
-- Classes (every table in schema public MUST be listed; an unlisted table aborts the script before anything is granted = fail closed):
--   mutable      (56)  SELECT, INSERT, UPDATE
--   append_only  (16)  SELECT, INSERT   (the guard triggers already refuse UPDATE/DELETE; the privilege layer says the same)
--   read_only    (4)   SELECT            (R-02 authorizations: written only by tl_bootstrap_authorizer / tl_bootstrap_revoker, consumed by a SECURITY DEFINER trigger;
--                                         i7f2d4e6a8b0: archived_identities (display of historical attribution) and retired_login_emails (guard trigger))
--   none         (5)   no access        (alembic_version belongs to the migration runner; the three account-deletion tables and the sealed
--                                         archived_identity_contacts are reached only through the tl_account_deleter SECURITY DEFINER functions, step 4b)
-- DELETE, TRUNCATE, REFERENCES and TRIGGER are never granted. Sequences: no privilege (both sequences are identity sequences, which need none for INSERT).
-- Functions: EXECUTE only on the non-trigger, non-SECURITY DEFINER application functions the guards call as the invoking role. Default privileges for tl_app: none.
-- A table added by a later migration therefore starts with NO access for tl_app until it is classified here and this script is re-run.
\set ON_ERROR_STOP on
BEGIN;
CREATE TEMP TABLE _policy (tbl text PRIMARY KEY, class text NOT NULL) ON COMMIT DROP;
INSERT INTO _policy VALUES
  ('ai_dataset_items', 'mutable'),
  ('ai_dataset_versions', 'mutable'),
  ('ai_datasets', 'mutable'),
  ('ai_evaluation_requests', 'mutable'),
  ('ai_training_resume_requests', 'mutable'),
  ('ai_evaluation_runs', 'mutable'),
  ('ai_model_task_bindings', 'mutable'),
  ('ai_model_task_configs', 'mutable'),
  ('ai_model_version_tasks', 'mutable'),
  ('ai_model_versions', 'mutable'),
  ('ai_models', 'mutable'),
  ('ai_training_jobs', 'mutable'),
  ('assignments', 'mutable'),
  ('chat_messages', 'mutable'),
  ('chat_sessions', 'mutable'),
  ('chunk_embeddings', 'mutable'),
  ('courses', 'mutable'),
  ('enrollments', 'mutable'),
  ('external_dataset_files', 'mutable'),
  ('external_dataset_imports', 'mutable'),
  ('external_dataset_records', 'mutable'),
  ('grading_results', 'mutable'),
  ('learning_analytics', 'mutable'),
  ('lesson_sections', 'mutable'),
  ('lessons', 'mutable'),
  ('message_feedback', 'mutable'),
  ('progress', 'mutable'),
  ('slide_chunks', 'mutable'),
  ('slide_decks', 'mutable'),
  ('slide_page_feedback', 'mutable'),
  ('slide_pages', 'mutable'),
  ('speaking_categories', 'mutable'),
  ('speaking_evaluation_runs', 'mutable'),
  ('speaking_questions', 'mutable'),
  ('speaking_reference_sentences', 'mutable'),
  ('speaking_session_turns', 'mutable'),
  ('speaking_sessions', 'mutable'),
  ('speaking_submission_shares', 'mutable'),
  ('speaking_submissions', 'mutable'),
  ('speaking_topics', 'mutable'),
  ('speaking_vocabulary_items', 'mutable'),
  ('student_notes', 'mutable'),
  ('submissions', 'mutable'),
  ('support_requests', 'mutable'),
  ('teacher_notes', 'mutable'),
  ('teacher_training_assignments', 'mutable'),
  ('teacher_training_recordings', 'mutable'),
  ('teacher_training_tasks', 'mutable'),
  ('training_ai_reveals', 'mutable'),
  ('training_dataset_members', 'mutable'),
  ('training_dataset_versions', 'mutable'),
  ('training_datasets', 'mutable'),
  ('training_machine_transcripts', 'mutable'),
  ('training_review_claims', 'mutable'),
  ('training_sample_revisions', 'mutable'),
  ('training_samples', 'mutable'),
  ('users', 'mutable'),
  ('ai_center_audit_events', 'append_only'),
  ('ai_model_audit_logs', 'append_only'),
  ('ai_model_status_events', 'append_only'),
  ('ai_training_events', 'append_only'),
  ('training_benchmark_exclusions', 'append_only'),
  ('training_claim_events', 'append_only'),
  ('training_consents', 'append_only'),
  ('training_sample_annotations', 'append_only'),
  ('training_sample_reviews', 'append_only'),
  ('training_sample_scores', 'append_only'),
  ('ai_bootstrap_authorizations', 'read_only'),
  ('ai_runner_audit_events', 'read_only'),
  ('training_consent_policy_versions', 'mutable'),
  ('training_adult_attestations', 'append_only'),
  ('training_staff_consents', 'append_only'),
  ('training_audio_deletions', 'append_only'),
  ('training_dataset_version_replacements', 'append_only'),
  ('training_participation','append_only'),
  ('user_consents','append_only'),
  ('synthetic_gold_items','mutable'),
  ('synthetic_gold_annotations','append_only'),
  ('synthetic_gold_dataset_versions','mutable'),
  ('synthetic_gold_dataset_members','mutable'),
  ('synthetic_gold_annotator_registry','append_only'),
  ('synthetic_gold_audit','append_only'),
  ('synthetic_gold_assignments','append_only'),
  ('synthetic_gold_guide_acks','append_only'),
  ('synthetic_gold_skips','append_only'),
  ('speaking_evaluation_attempts','append_only'),
  ('capture_sessions','append_only'),
  ('capture_chunks','append_only'),
  ('capture_finishes','append_only'),
  ('capture_proofs','append_only'),
  ('training_gold_review_configs','append_only'),
  ('training_gold_config_decisions','append_only'),
  ('training_gold_evaluations','append_only'),
  ('training_sample_adjudications','append_only'),
  ('training_submission_events','append_only'),
  ('training_consent_policy_events', 'read_only'),
  ('slide_annotations', 'mutable'),            -- Round 17: personal slide annotations (soft delete via deleted_at; no DELETE)
  ('ai_daily_limit_settings', 'append_only'),  -- Round 17: Admin daily AI limit history (trigger refuses UPDATE/DELETE)
  ('password_reset_tokens', 'mutable'),        -- Round 17: hashed reset tokens (used_at / invalidated_at are set by UPDATE; no DELETE)
  ('auth_security_events', 'append_only'),     -- Round 17: password-reset audit (trigger refuses UPDATE/DELETE)
  ('account_deletion_protections', 'none'),    -- g5d0b2c4e6f8: read only by the account-deletion functions (tl_account_deleter, step 4b)
  ('admin_account_deletion_events', 'none'),   -- g5d0b2c4e6f8: append-only deletion audit, written only by the account-deletion functions (step 4b)
  ('account_deletion_protection_revocations', 'none'), -- h6e1c3d5f7a9: append-only revocations of the protection list, read only by the functions (step 4b)
  ('identity_principals', 'append_only'),     -- i7f2d4e6a8b0: permanent historical identities; tl_app INSERTs through the users BEFORE INSERT trigger
  ('archived_identities', 'read_only'),       -- i7f2d4e6a8b0: archive records (labels, role, when/how); written only by the archival functions
  ('retired_login_emails', 'read_only'),      -- i7f2d4e6a8b0: SHA-256 of retired login e-mails; read by the users guard trigger
  ('archived_identity_contacts', 'none'),     -- i7f2d4e6a8b0: sealed original e-mail / name; only the provenance function reads it
  ('account_audit_events', 'read_only'),       -- k9h4f6a8c0d2 (final security remediation, G-06): append-only account audit, written only by the users trigger / refusal function
  ('speaking_review_routing', 'read_only'),    -- n4e7g9i1k3m5, renamed by o5f8h0j2l4n6 (Speaking review): who the designated Teacher/Admin are; written by maintenance only
  ('speaking_reviews', 'mutable'),             -- workflow row (guard trigger: status graph, immutable AI provenance, no DELETE)
  ('speaking_review_assessments', 'append_only'),
  ('speaking_review_decisions', 'append_only'),
  ('speaking_review_events', 'append_only'),   -- audit rows, inserted by the speaking_reviews trigger
  ('alembic_version', 'none');
DO $$
DECLARE missing text; stale text;
BEGIN
  SELECT string_agg(c.relname, ', ' ORDER BY c.relname) INTO missing FROM pg_class c
   WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p') AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e')
     AND c.relname NOT IN (SELECT tbl FROM _policy);
  IF missing IS NOT NULL THEN RAISE EXCEPTION 'privilege policy: unclassified table(s) in schema public: %. Classify them in 30_privilege_policy.sql first (nothing was granted).', missing; END IF;
  SELECT string_agg(tbl, ', ' ORDER BY tbl) INTO stale FROM _policy WHERE to_regclass('public.' || quote_ident(tbl)) IS NULL AND tbl <> 'ai_bootstrap_authorizations';
  IF stale IS NOT NULL THEN RAISE EXCEPTION 'privilege policy: listed table(s) do not exist: %', stale; END IF;
END $$;
-- 1. start from nothing for tl_app and PUBLIC on application objects
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM tl_app;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM tl_app;
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT c.oid::regclass AS t FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p','S','v','m')
            AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e') LOOP
    EXECUTE format('REVOKE ALL ON %s FROM PUBLIC', r.t);
  END LOOP;
  -- 2. per-table grants from the policy
  FOR r IN SELECT p.tbl, p.class FROM _policy p WHERE to_regclass('public.' || quote_ident(p.tbl)) IS NOT NULL LOOP
    IF r.class = 'mutable' THEN EXECUTE format('GRANT SELECT, INSERT, UPDATE ON public.%I TO tl_app', r.tbl);
    ELSIF r.class = 'append_only' THEN EXECUTE format('GRANT SELECT, INSERT ON public.%I TO tl_app', r.tbl);
    ELSIF r.class = 'read_only' THEN EXECUTE format('GRANT SELECT ON public.%I TO tl_app', r.tbl);
    END IF;
  END LOOP;
  -- 3. functions (extension functions such as pgvector's are not touched)
  FOR r IN SELECT p.oid, p.prorettype = 'trigger'::regtype AS is_trigger, p.prosecdef FROM pg_proc p
            WHERE p.pronamespace = 'public'::regnamespace AND p.prokind IN ('f','p') AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e') LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC, tl_app', r.oid::regprocedure);
    IF NOT r.is_trigger AND NOT r.prosecdef THEN EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO tl_app', r.oid::regprocedure); END IF;
  END LOOP;
END $$;
-- 4. the R-02 table, when present: explicit, independent of everything above
DO $$ BEGIN
  IF to_regclass('public.ai_bootstrap_authorizations') IS NOT NULL THEN
    EXECUTE 'REVOKE ALL ON ai_bootstrap_authorizations FROM PUBLIC';
    EXECUTE 'REVOKE ALL ON ai_bootstrap_authorizations FROM tl_app';
    EXECUTE 'GRANT SELECT ON ai_bootstrap_authorizations TO tl_app';
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tl_bootstrap_authorizer') THEN
      EXECUTE 'REVOKE ALL ON ai_bootstrap_authorizations FROM tl_bootstrap_authorizer'; EXECUTE 'GRANT SELECT, INSERT ON ai_bootstrap_authorizations TO tl_bootstrap_authorizer'; END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tl_bootstrap_revoker') THEN
      EXECUTE 'REVOKE ALL ON ai_bootstrap_authorizations FROM tl_bootstrap_revoker'; EXECUTE 'GRANT SELECT ON ai_bootstrap_authorizations TO tl_bootstrap_revoker';
      EXECUTE 'GRANT UPDATE (revoked_at, revoked_by) ON ai_bootstrap_authorizations TO tl_bootstrap_revoker'; END IF;
  END IF;
END $$;
-- 4b. admin account deletion (migrations g5d0b2c4e6f8 + h6e1c3d5f7a9, owner decisions D1-D4). tl_account_deleter (NOLOGIN, db_roles/10) owns the four
--     SECURITY DEFINER functions and gets exactly what they need:
--       SELECT on the tables they read (the reviewed FK tables, users, lessons, chat_messages, the 4 audit tables without FK, the 2 own tables);
--       DELETE on the D3 allowlist tables + users (nothing else);
--       UPDATE on the single column updated_at of users/courses/chat_sessions/chat_messages, ONLY because SELECT ... FOR UPDATE row locks require an
--       UPDATE privilege (the functions never UPDATE anything);
--       INSERT on its own append-only audit table.
--     tl_app gets EXECUTE on the three entry points only (check, delete, record_refusal) (they are SECURITY DEFINER, so step 3 granted nothing). tl_app still has no DELETE anywhere.
DO $$
DECLARE t text;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tl_account_deleter') THEN
    IF to_regprocedure('public.admin_delete_user_account(uuid,uuid,text,uuid)') IS NOT NULL THEN
      RAISE EXCEPTION 'role tl_account_deleter is missing: run 10_create_roles.sql and 20_ownership_and_schema.sql first (nothing was granted)';
    END IF;
    RETURN;
  END IF;
  REVOKE ALL ON ALL TABLES IN SCHEMA public FROM tl_account_deleter;      -- also revokes its column privileges
  REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM tl_account_deleter;
  IF to_regprocedure('public.admin_delete_user_account(uuid,uuid,text,uuid)') IS NULL THEN RETURN; END IF;
  IF (SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE oid = to_regprocedure('public.admin_delete_user_account(uuid,uuid,text,uuid)')) <> 'tl_account_deleter'
     OR (SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE oid = to_regprocedure('public.admin_account_deletion_record_refusal(uuid,uuid,text,uuid)')) IS DISTINCT FROM 'tl_account_deleter'
     OR (SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE oid = to_regprocedure('public.account_archive_execute(uuid,uuid,text,uuid,text)')) IS DISTINCT FROM 'tl_account_deleter'
     OR (SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE oid = to_regprocedure('public.admin_archive_login_identity(uuid,uuid,text,uuid)')) IS DISTINCT FROM 'tl_account_deleter'
     OR (SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE oid = to_regprocedure('public.operator_archive_login_identity(uuid,text,uuid)')) IS DISTINCT FROM 'tl_account_deleter'
     OR (SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE oid = to_regprocedure('public.admin_archived_identity_provenance(uuid,uuid)')) IS DISTINCT FROM 'tl_account_deleter' THEN
    RAISE EXCEPTION 'account-deletion functions are not owned by tl_account_deleter: run 20_ownership_and_schema.sql first (nothing was granted)';
  END IF;
  FOREACH t IN ARRAY ARRAY['account_deletion_protections', 'account_deletion_protection_revocations', 'admin_account_deletion_events', 'ai_bootstrap_authorizations',
      'identity_principals', 'archived_identities', 'archived_identity_contacts', 'retired_login_emails', 'ai_center_audit_events',
      'ai_daily_limit_settings', 'ai_dataset_versions', 'ai_datasets', 'ai_evaluation_requests', 'ai_evaluation_runs', 'ai_model_audit_logs',
      'ai_model_status_events', 'ai_model_task_bindings', 'ai_model_task_configs', 'ai_model_versions', 'ai_models', 'ai_training_jobs',
      'ai_training_resume_requests', 'auth_security_events', 'capture_finishes', 'capture_proofs', 'capture_sessions', 'chat_messages', 'chat_sessions',
      'courses', 'enrollments', 'external_dataset_imports', 'learning_analytics', 'lessons', 'message_feedback', 'password_reset_tokens', 'progress',
      'slide_annotations', 'slide_page_feedback', 'speaking_evaluation_runs', 'speaking_sessions', 'speaking_submission_shares', 'speaking_submissions',
      'student_notes', 'submissions', 'support_requests', 'synthetic_gold_annotations', 'synthetic_gold_annotator_registry', 'synthetic_gold_assignments',
      'synthetic_gold_audit', 'synthetic_gold_dataset_versions', 'synthetic_gold_guide_acks', 'synthetic_gold_items', 'synthetic_gold_skips',
      'teacher_training_assignments', 'teacher_training_tasks', 'training_adult_attestations', 'training_ai_reveals', 'training_audio_deletions',
      'training_benchmark_exclusions', 'training_claim_events', 'training_consent_policy_events', 'training_consent_policy_versions', 'training_consents',
      'training_dataset_version_replacements', 'training_dataset_versions', 'training_datasets', 'training_gold_config_decisions',
      'training_gold_review_configs', 'training_machine_transcripts', 'training_participation', 'training_review_claims', 'training_sample_adjudications',
      'training_sample_annotations', 'training_sample_reviews', 'training_sample_revisions', 'training_samples', 'training_staff_consents',
      'training_submission_events', 'user_consents', 'users'] LOOP
    CONTINUE WHEN t = 'ai_bootstrap_authorizations' AND to_regclass('public.ai_bootstrap_authorizations') IS NULL;
    EXECUTE format('GRANT SELECT ON public.%I TO tl_account_deleter', t);
  END LOOP;
  FOREACH t IN ARRAY ARRAY['users', 'enrollments', 'progress', 'chat_sessions', 'chat_messages', 'student_notes', 'support_requests',
                           'password_reset_tokens', 'courses'] LOOP
    EXECUTE format('GRANT DELETE ON public.%I TO tl_account_deleter', t);
  END LOOP;
  FOREACH t IN ARRAY ARRAY['users', 'courses', 'chat_sessions', 'chat_messages'] LOOP
    EXECUTE format('GRANT UPDATE (updated_at) ON public.%I TO tl_account_deleter', t);
  END LOOP;
  GRANT INSERT ON public.admin_account_deletion_events TO tl_account_deleter;
  -- i7f2d4e6a8b0 archival: write the three archive tables, invalidate open reset tokens (one column only)
  GRANT INSERT ON public.archived_identities, public.archived_identity_contacts, public.retired_login_emails TO tl_account_deleter;
  GRANT UPDATE (invalidated_at) ON public.password_reset_tokens TO tl_account_deleter;
  GRANT EXECUTE ON FUNCTION public.admin_account_deletion_check(uuid, uuid) TO tl_app;
  GRANT EXECUTE ON FUNCTION public.admin_delete_user_account(uuid, uuid, text, uuid) TO tl_app;
  GRANT EXECUTE ON FUNCTION public.admin_account_deletion_record_refusal(uuid, uuid, text, uuid) TO tl_app;  -- h6e1c3d5f7a9: audit-only refusal entry
  GRANT EXECUTE ON FUNCTION public.admin_archive_login_identity(uuid, uuid, text, uuid) TO tl_app;          -- i7f2d4e6a8b0: Admin archival entry
  GRANT EXECUTE ON FUNCTION public.admin_archived_identity_provenance(uuid, uuid) TO tl_app;                -- i7f2d4e6a8b0: Admin provenance review
  -- account_archive_execute (internal) and operator_archive_login_identity (superuser maintenance) are granted to NOBODY.
END $$;
-- 4c. account audit (k9h4f6a8c0d2, G-06): the refusal entry point is SECURITY DEFINER (step 3 granted nothing); tl_app may call it. The users audit trigger is granted to nobody.
DO $$ BEGIN
  IF to_regprocedure('public.account_audit_record_refusal(uuid,uuid,text,text,text)') IS NOT NULL THEN
    GRANT EXECUTE ON FUNCTION public.account_audit_record_refusal(uuid, uuid, text, text, text) TO tl_app;
  END IF;
END $$;
-- 5. default privileges: objects created LATER by the migrator or the owner get NOTHING for tl_app (the previous design granted SELECT/INSERT/UPDATE here).
--    New functions are not executable by PUBLIC.
ALTER DEFAULT PRIVILEGES FOR ROLE tl_migrator IN SCHEMA public REVOKE ALL ON TABLES FROM tl_app;
ALTER DEFAULT PRIVILEGES FOR ROLE tl_migrator IN SCHEMA public REVOKE ALL ON SEQUENCES FROM tl_app;
ALTER DEFAULT PRIVILEGES FOR ROLE tl_migrator IN SCHEMA public REVOKE ALL ON FUNCTIONS FROM tl_app;
ALTER DEFAULT PRIVILEGES FOR ROLE tl_owner    IN SCHEMA public REVOKE ALL ON TABLES FROM tl_app;
ALTER DEFAULT PRIVILEGES FOR ROLE tl_owner    IN SCHEMA public REVOKE ALL ON SEQUENCES FROM tl_app;
ALTER DEFAULT PRIVILEGES FOR ROLE tl_owner    IN SCHEMA public REVOKE ALL ON FUNCTIONS FROM tl_app;
ALTER DEFAULT PRIVILEGES FOR ROLE tl_migrator REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE tl_owner    REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
COMMIT;
