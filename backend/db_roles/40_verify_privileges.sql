-- TLearn privilege and ownership VERIFICATION (read-only, fail closed): any deviation raises an exception (psql ON_ERROR_STOP => non-zero exit). Day 5M.
-- Independent of 30_privilege_policy.sql on purpose (its own copy of the classification). Run as the migrator or a superuser:
--   psql -v ON_ERROR_STOP=1 -v ext_owner=<original owner of the extensions> -f 40_verify_privileges.sql
\set ON_ERROR_STOP on
CREATE TEMP TABLE _v (check_name text, bad bigint, detail text);
CREATE TEMP TABLE _cls (tbl text PRIMARY KEY, class text NOT NULL);
INSERT INTO _cls VALUES
  ('ai_dataset_items','mutable'),
  ('ai_evaluation_requests','mutable'),
  ('ai_training_resume_requests','mutable'),
  ('ai_center_audit_events','append_only'),
  ('ai_dataset_versions','mutable'),
  ('ai_datasets','mutable'),
  ('ai_evaluation_runs','mutable'),
  ('ai_model_task_bindings','mutable'),
  ('ai_model_task_configs','mutable'),
  ('ai_model_version_tasks','mutable'),
  ('ai_model_versions','mutable'),
  ('ai_models','mutable'),
  ('ai_training_jobs','mutable'),
  ('assignments','mutable'),
  ('chat_messages','mutable'),
  ('chat_sessions','mutable'),
  ('chunk_embeddings','mutable'),
  ('courses','mutable'),
  ('enrollments','mutable'),
  ('external_dataset_files','mutable'),
  ('external_dataset_imports','mutable'),
  ('external_dataset_records','mutable'),
  ('grading_results','mutable'),
  ('learning_analytics','mutable'),
  ('lesson_sections','mutable'),
  ('lessons','mutable'),
  ('message_feedback','mutable'),
  ('progress','mutable'),
  ('slide_chunks','mutable'),
  ('slide_decks','mutable'),
  ('slide_page_feedback','mutable'),
  ('slide_pages','mutable'),
  ('speaking_categories','mutable'),
  ('speaking_evaluation_runs','mutable'),
  ('speaking_questions','mutable'),
  ('speaking_reference_sentences','mutable'),
  ('speaking_session_turns','mutable'),
  ('speaking_sessions','mutable'),
  ('speaking_submission_shares','mutable'),
  ('speaking_submissions','mutable'),
  ('speaking_topics','mutable'),
  ('speaking_vocabulary_items','mutable'),
  ('student_notes','mutable'),
  ('submissions','mutable'),
  ('support_requests','mutable'),
  ('teacher_notes','mutable'),
  ('teacher_training_assignments','mutable'),
  ('teacher_training_recordings','mutable'),
  ('teacher_training_tasks','mutable'),
  ('training_ai_reveals','mutable'),
  ('training_dataset_members','mutable'),
  ('training_dataset_versions','mutable'),
  ('training_datasets','mutable'),
  ('training_machine_transcripts','mutable'),
  ('training_review_claims','mutable'),
  ('training_sample_revisions','mutable'),
  ('training_samples','mutable'),
  ('users','mutable'),
  ('ai_model_audit_logs','append_only'),
  ('ai_model_status_events','append_only'),
  ('ai_training_events','append_only'),
  ('training_benchmark_exclusions','append_only'),
  ('training_claim_events','append_only'),
  ('training_consents','append_only'),
  ('training_sample_annotations','append_only'),
  ('training_sample_reviews','append_only'),
  ('training_sample_scores','append_only'),
  ('ai_bootstrap_authorizations','read_only'),
  ('ai_runner_audit_events','read_only'),
  ('training_consent_policy_versions','mutable'),
  ('training_adult_attestations','append_only'),
  ('training_staff_consents','append_only'),
  ('training_audio_deletions','append_only'),
  ('training_dataset_version_replacements','append_only'),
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
  ('training_consent_policy_events','read_only'),
  ('slide_annotations','mutable'),
  ('ai_daily_limit_settings','append_only'),
  ('password_reset_tokens','mutable'),
  ('auth_security_events','append_only'),
  ('account_deletion_protections','none'),
  ('admin_account_deletion_events','none'),
  ('account_deletion_protection_revocations','none'),
  ('identity_principals','append_only'),
  ('archived_identities','read_only'),
  ('retired_login_emails','read_only'),
  ('archived_identity_contacts','none'),
  ('speaking_review_routing','read_only'),     -- n4e7g9i1k3m5, renamed by o5f8h0j2l4n6
  ('speaking_reviews','mutable'),
  ('speaking_review_assessments','append_only'),
  ('speaking_review_decisions','append_only'),
  ('speaking_review_events','append_only'),
  ('account_audit_events','read_only'),
  ('alembic_version','none');
-- admin account deletion + identity archival (g5d0b2c4e6f8 + h6e1c3d5f7a9 + i7f2d4e6a8b0): the eight functions owned by tl_account_deleter;
-- tl_app may EXECUTE the five entry points only (the internal archive function and the operator entry are granted to nobody).
CREATE TEMP TABLE _delfn (oid oid, entry boolean);
INSERT INTO _delfn SELECT to_regprocedure('public.account_deletion_assess(uuid)'), false
  UNION ALL SELECT to_regprocedure('public.admin_account_deletion_check(uuid,uuid)'), true
  UNION ALL SELECT to_regprocedure('public.admin_delete_user_account(uuid,uuid,text,uuid)'), true
  UNION ALL SELECT to_regprocedure('public.admin_account_deletion_record_refusal(uuid,uuid,text,uuid)'), true
  UNION ALL SELECT to_regprocedure('public.admin_archive_login_identity(uuid,uuid,text,uuid)'), true
  UNION ALL SELECT to_regprocedure('public.admin_archived_identity_provenance(uuid,uuid)'), true
  UNION ALL SELECT to_regprocedure('public.account_archive_execute(uuid,uuid,text,uuid,text)'), false
  UNION ALL SELECT to_regprocedure('public.operator_archive_login_identity(uuid,text,uuid)'), false;
-- 1. ownership
INSERT INTO _v SELECT 'relations owned by tl_owner', count(*), string_agg(c.oid::regclass::text || '=' || pg_get_userbyid(c.relowner), ', ')
  FROM pg_class c WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p','v','m','S') AND pg_get_userbyid(c.relowner) <> 'tl_owner'
   AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid='pg_class'::regclass AND d.objid=c.oid AND d.deptype='e') AND c.relpersistence <> 't';
INSERT INTO _v SELECT 'enum/domain types owned by tl_owner', count(*), string_agg(t.oid::regtype::text, ', ') FROM pg_type t WHERE t.typnamespace='public'::regnamespace AND t.typtype IN ('e','d')
   AND pg_get_userbyid(t.typowner) <> 'tl_owner' AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid='pg_type'::regclass AND d.objid=t.oid AND d.deptype='e');
INSERT INTO _v SELECT 'functions owned by tl_owner (except the eight account-deletion / archival functions)', count(*), string_agg(p.oid::regprocedure::text, ', ') FROM pg_proc p WHERE p.pronamespace='public'::regnamespace AND p.prokind IN ('f','p')
   AND pg_get_userbyid(p.proowner) <> 'tl_owner' AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid='pg_proc'::regclass AND d.objid=p.oid AND d.deptype='e')
   AND p.oid NOT IN (SELECT oid FROM _delfn WHERE oid IS NOT NULL);
INSERT INTO _v SELECT 'database and schema public owned by tl_owner', (SELECT count(*) FROM pg_database WHERE datname=current_database() AND pg_get_userbyid(datdba)<>'tl_owner')
   + (SELECT count(*) FROM pg_namespace WHERE nspname='public' AND pg_get_userbyid(nspowner) NOT IN ('tl_owner','pg_database_owner')), NULL;
INSERT INTO _v SELECT 'no object owned by a login role (tl_migrator, tl_app, tl_bootstrap_*)',
  (SELECT count(*) FROM pg_class WHERE relpersistence <> 't' AND pg_get_userbyid(relowner) IN ('tl_migrator','tl_app','tl_bootstrap_authorizer','tl_bootstrap_revoker'))
 +(SELECT count(*) FROM pg_proc WHERE pg_get_userbyid(proowner) IN ('tl_migrator','tl_app','tl_bootstrap_authorizer','tl_bootstrap_revoker'))
 +(SELECT count(*) FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace WHERE n.nspname NOT LIKE 'pg\_temp\_%' AND n.nspname NOT LIKE 'pg\_toast\_temp\_%' AND pg_get_userbyid(t.typowner) IN ('tl_migrator','tl_app','tl_bootstrap_authorizer','tl_bootstrap_revoker'))
 +(SELECT count(*) FROM pg_namespace WHERE nspname NOT LIKE 'pg\_temp\_%' AND nspname NOT LIKE 'pg\_toast\_temp\_%' AND pg_get_userbyid(nspowner) IN ('tl_migrator','tl_app','tl_bootstrap_authorizer','tl_bootstrap_revoker')), NULL;
INSERT INTO _v SELECT 'extension members keep their original owner ' || :'ext_owner', count(*), NULL FROM (
  SELECT pg_get_userbyid(c.relowner) o FROM pg_class c JOIN pg_depend d ON d.classid='pg_class'::regclass AND d.objid=c.oid AND d.deptype='e' WHERE c.relnamespace='public'::regnamespace
  UNION ALL SELECT pg_get_userbyid(p.proowner) FROM pg_proc p JOIN pg_depend d ON d.classid='pg_proc'::regclass AND d.objid=p.oid AND d.deptype='e' WHERE p.pronamespace='public'::regnamespace) x WHERE o <> :'ext_owner';
-- 2. tables: every table classified, exact privilege set per class (S=SELECT I=INSERT U=UPDATE; D, T, R, G must never be present)
INSERT INTO _v SELECT 'every table in schema public is classified', count(*), string_agg(c.relname, ', ') FROM pg_class c WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p','v','m')
   AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid='pg_class'::regclass AND d.objid=c.oid AND d.deptype='e') AND c.relname NOT IN (SELECT tbl FROM _cls);
INSERT INTO _v SELECT 'tl_app privilege set equals the class expectation for every table (' || (SELECT count(*) FROM _cls) || ' tables: ' || (SELECT string_agg(k || '=' || n, ' ' ORDER BY k) FROM (SELECT class k, count(*) n FROM _cls GROUP BY class) q) || ')', count(*),
  string_agg(c.relname || ' expected ' || x.class || ' have ' || h.have, '; ') FROM pg_class c JOIN _cls x ON x.tbl = c.relname
  CROSS JOIN LATERAL (SELECT concat_ws('', CASE WHEN has_table_privilege('tl_app', c.oid, 'SELECT') THEN 'S' END, CASE WHEN has_table_privilege('tl_app', c.oid, 'INSERT') THEN 'I' END,
      CASE WHEN has_table_privilege('tl_app', c.oid, 'UPDATE') THEN 'U' END, CASE WHEN has_table_privilege('tl_app', c.oid, 'DELETE') THEN 'D' END, CASE WHEN has_table_privilege('tl_app', c.oid, 'TRUNCATE') THEN 'T' END,
      CASE WHEN has_table_privilege('tl_app', c.oid, 'REFERENCES') THEN 'R' END, CASE WHEN has_table_privilege('tl_app', c.oid, 'TRIGGER') THEN 'G' END) AS have) h
  WHERE c.relnamespace='public'::regnamespace AND h.have <> CASE x.class WHEN 'mutable' THEN 'SIU' WHEN 'append_only' THEN 'SI' WHEN 'read_only' THEN 'S' ELSE '' END;
INSERT INTO _v SELECT 'no column-level privilege for tl_app anywhere (table-level grants only)', count(*), NULL FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
  WHERE c.relnamespace='public'::regnamespace AND a.attacl IS NOT NULL AND EXISTS (SELECT 1 FROM aclexplode(a.attacl) e WHERE e.grantee='tl_app'::regrole);
INSERT INTO _v SELECT 'PUBLIC has no privilege on any application table or sequence', count(*), string_agg(c.relname, ', ') FROM pg_class c WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p','v','m','S')
   AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid='pg_class'::regclass AND d.objid=c.oid AND d.deptype='e') AND c.relpersistence <> 't'
   AND EXISTS (SELECT 1 FROM aclexplode(c.relacl) e WHERE e.grantee = 0);
-- 3. sequences: tl_app has no privilege (identity sequences need none for INSERT)
INSERT INTO _v SELECT 'tl_app has no privilege on any sequence', count(*), string_agg(c.relname, ', ') FROM pg_class c WHERE c.relnamespace='public'::regnamespace AND c.relkind='S'
   AND (has_sequence_privilege('tl_app', c.oid, 'USAGE') OR has_sequence_privilege('tl_app', c.oid, 'SELECT') OR has_sequence_privilege('tl_app', c.oid, 'UPDATE'));
-- 4. functions
INSERT INTO _v SELECT 'tl_app EXECUTE exactly on non-trigger, non-SECURITY-DEFINER application functions plus the two account-deletion entry points', count(*), string_agg(p.oid::regprocedure::text, ', ') FROM pg_proc p
   WHERE p.pronamespace='public'::regnamespace AND p.prokind IN ('f','p') AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid='pg_proc'::regclass AND d.objid=p.oid AND d.deptype='e')
   AND has_function_privilege('tl_app', p.oid, 'EXECUTE') IS DISTINCT FROM ((p.prorettype <> 'trigger'::regtype AND NOT p.prosecdef) OR p.oid IN (SELECT oid FROM _delfn WHERE entry AND oid IS NOT NULL) OR p.oid = to_regprocedure('public.account_audit_record_refusal(uuid,uuid,text,text,text)'));
INSERT INTO _v SELECT 'PUBLIC has no EXECUTE on any application function', count(*), string_agg(p.oid::regprocedure::text, ', ') FROM pg_proc p
   WHERE p.pronamespace='public'::regnamespace AND p.prokind IN ('f','p') AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid='pg_proc'::regclass AND d.objid=p.oid AND d.deptype='e')
   AND (p.proacl IS NULL OR EXISTS (SELECT 1 FROM aclexplode(p.proacl) e WHERE e.grantee = 0));
-- P4: EXACTLY three SECURITY DEFINER functions, each identified by schema + name + argument list, owned by tl_owner, search_path pinned to exactly "pg_catalog, public".
--     Missing function, extra SECURITY DEFINER function (in ANY non-system schema), wrong owner, wrong/absent/extra config = FAIL (and the script exits non-zero).
INSERT INTO _v
SELECT 'SECURITY DEFINER functions: exactly public.ai_bootstrap_consume(), public.ai_runner_audit_event(), public.training_policy_event() and (k9h4f6a8c0d2) public.account_audit_users_trigger(), public.account_audit_record_refusal(...), owned by tl_owner, proconfig exactly search_path=pg_catalog, public',
       (SELECT count(*) FROM (VALUES ('public.ai_bootstrap_consume()'), ('public.ai_runner_audit_event()'), ('public.training_policy_event()'), ('public.account_audit_users_trigger()'), ('public.account_audit_record_refusal(p_actor uuid, p_target uuid, p_action text, p_reason_code text, p_request_id text)')) AS want(sig)
         WHERE NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                            WHERE p.prosecdef AND format('%s.%s(%s)', n.nspname, p.proname, pg_get_function_identity_arguments(p.oid)) = want.sig))            -- missing (or no longer SECURITY DEFINER)
     + (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
         WHERE p.prosecdef AND n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\_toast%'
           AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e')
           AND format('%s.%s(%s)', n.nspname, p.proname, pg_get_function_identity_arguments(p.oid))
               NOT IN ('public.ai_bootstrap_consume()', 'public.ai_runner_audit_event()', 'public.training_policy_event()', 'public.account_audit_users_trigger()', 'public.account_audit_record_refusal(p_actor uuid, p_target uuid, p_action text, p_reason_code text, p_request_id text)')
           AND p.oid NOT IN (SELECT oid FROM _delfn WHERE oid IS NOT NULL))                                                                                -- extra (account deletion: checked below)
     + (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
         WHERE p.prosecdef AND format('%s.%s(%s)', n.nspname, p.proname, pg_get_function_identity_arguments(p.oid))
               IN ('public.ai_bootstrap_consume()', 'public.ai_runner_audit_event()', 'public.training_policy_event()', 'public.account_audit_users_trigger()', 'public.account_audit_record_refusal(p_actor uuid, p_target uuid, p_action text, p_reason_code text, p_request_id text)')
           AND (pg_get_userbyid(p.proowner) <> 'tl_owner' OR p.proconfig IS DISTINCT FROM ARRAY['search_path=pg_catalog, public']::text[])),            -- wrong owner / search_path
       (SELECT string_agg(format('%s.%s(%s) owner=%s config=%s secdef=%s', n.nspname, p.proname, pg_get_function_identity_arguments(p.oid), pg_get_userbyid(p.proowner), p.proconfig, p.prosecdef), '; ' ORDER BY p.proname)
          FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'public' AND (p.prosecdef OR p.proname IN ('ai_bootstrap_consume', 'ai_runner_audit_event', 'training_policy_event', 'account_audit_users_trigger', 'account_audit_record_refusal')));
-- 4b. admin account deletion (migration g5d0b2c4e6f8, owner decisions D1-D4)
INSERT INTO _v SELECT 'account deletion: all eight functions exist, SECURITY DEFINER, owned by tl_account_deleter, proconfig exactly search_path=pg_catalog, public, no PUBLIC EXECUTE',
  (SELECT count(*) FROM _delfn WHERE oid IS NULL)
 + (SELECT count(*) FROM pg_proc p JOIN _delfn f ON f.oid = p.oid
     WHERE NOT p.prosecdef OR pg_get_userbyid(p.proowner) <> 'tl_account_deleter' OR p.proconfig IS DISTINCT FROM ARRAY['search_path=pg_catalog, public']::text[]
        OR p.proacl IS NULL OR EXISTS (SELECT 1 FROM aclexplode(p.proacl) e WHERE e.grantee = 0)),
  (SELECT string_agg(format('%s owner=%s config=%s secdef=%s', p.oid::regprocedure, pg_get_userbyid(p.proowner), p.proconfig, p.prosecdef), '; ') FROM pg_proc p JOIN _delfn f ON f.oid = p.oid);
INSERT INTO _v SELECT 'account deletion: tl_account_deleter is NOLOGIN, NOINHERIT, no special attribute, member of no role; its only member is tl_owner (INHERIT, no SET)',
  (SELECT count(*) FROM pg_roles WHERE rolname = 'tl_account_deleter' AND (rolcanlogin OR rolinherit OR rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls))
 + (CASE WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tl_account_deleter') THEN 0 ELSE 1 END)
 + (SELECT count(*) FROM pg_auth_members WHERE member = to_regrole('tl_account_deleter'))
 + (SELECT count(*) FROM pg_auth_members m WHERE m.roleid = to_regrole('tl_account_deleter') AND (m.member <> 'tl_owner'::regrole OR NOT m.inherit_option OR m.set_option))
 + (CASE WHEN EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.roleid = to_regrole('tl_account_deleter') AND m.member = 'tl_owner'::regrole) THEN 0 ELSE 1 END), NULL;
INSERT INTO _v SELECT 'account deletion: tl_account_deleter owns exactly the eight functions and nothing else',
  (SELECT count(*) FROM pg_class WHERE relowner = to_regrole('tl_account_deleter'))
 + (SELECT count(*) FROM pg_type WHERE typowner = to_regrole('tl_account_deleter'))
 + (SELECT count(*) FROM pg_namespace WHERE nspowner = to_regrole('tl_account_deleter'))
 + (SELECT count(*) FROM pg_proc p WHERE p.proowner = to_regrole('tl_account_deleter') AND p.oid NOT IN (SELECT oid FROM _delfn WHERE oid IS NOT NULL)), NULL;
CREATE TEMP TABLE _delpriv (tbl text PRIMARY KEY, have text NOT NULL);
INSERT INTO _delpriv SELECT t, 'S' FROM unnest(ARRAY['account_deletion_protections', 'account_deletion_protection_revocations', 'identity_principals', 'ai_bootstrap_authorizations', 'ai_center_audit_events',
      'ai_daily_limit_settings', 'ai_dataset_versions', 'ai_datasets', 'ai_evaluation_requests', 'ai_evaluation_runs', 'ai_model_audit_logs',
      'ai_model_status_events', 'ai_model_task_bindings', 'ai_model_task_configs', 'ai_model_versions', 'ai_models', 'ai_training_jobs',
      'ai_training_resume_requests', 'auth_security_events', 'capture_finishes', 'capture_proofs', 'capture_sessions', 'external_dataset_imports',
      'learning_analytics', 'lessons', 'message_feedback', 'slide_annotations', 'slide_page_feedback', 'speaking_evaluation_runs', 'speaking_sessions',
      'speaking_submission_shares', 'speaking_submissions', 'submissions', 'synthetic_gold_annotations', 'synthetic_gold_annotator_registry',
      'synthetic_gold_assignments', 'synthetic_gold_audit', 'synthetic_gold_dataset_versions', 'synthetic_gold_guide_acks', 'synthetic_gold_items',
      'synthetic_gold_skips', 'teacher_training_assignments', 'teacher_training_tasks', 'training_adult_attestations', 'training_ai_reveals',
      'training_audio_deletions', 'training_benchmark_exclusions', 'training_claim_events', 'training_consent_policy_events',
      'training_consent_policy_versions', 'training_consents', 'training_dataset_version_replacements', 'training_dataset_versions', 'training_datasets',
      'training_gold_config_decisions', 'training_gold_review_configs', 'training_machine_transcripts', 'training_participation', 'training_review_claims',
      'training_sample_adjudications', 'training_sample_annotations', 'training_sample_reviews', 'training_sample_revisions', 'training_samples',
      'training_staff_consents', 'training_submission_events', 'user_consents']) t
  UNION ALL SELECT t, 'SD' FROM unnest(ARRAY['enrollments', 'progress', 'student_notes', 'support_requests']) t
  UNION ALL SELECT 'password_reset_tokens', 'SD+u+other'       -- i7f2d4e6a8b0: UPDATE on invalidated_at only (checked exactly below)
  UNION ALL SELECT t, 'SI' FROM unnest(ARRAY['archived_identities', 'archived_identity_contacts', 'retired_login_emails']) t
  UNION ALL SELECT t, 'SD+u' FROM unnest(ARRAY['users', 'courses', 'chat_sessions', 'chat_messages']) t
  UNION ALL SELECT 'admin_account_deletion_events', 'SI';
INSERT INTO _v SELECT 'account deletion: tl_account_deleter privilege set is exactly the reviewed one (S=SELECT I=INSERT D=DELETE, +u = UPDATE on column updated_at only, for row locks)', count(*),
  string_agg(c.relname || ' expected ' || coalesce(x.have, '') || ' have ' || h.have, '; ') FROM pg_class c LEFT JOIN _delpriv x ON x.tbl = c.relname
  CROSS JOIN LATERAL (SELECT concat_ws('', CASE WHEN has_table_privilege('tl_account_deleter', c.oid, 'SELECT') THEN 'S' END, CASE WHEN has_table_privilege('tl_account_deleter', c.oid, 'INSERT') THEN 'I' END,
      CASE WHEN has_table_privilege('tl_account_deleter', c.oid, 'UPDATE') THEN 'U' END, CASE WHEN has_table_privilege('tl_account_deleter', c.oid, 'DELETE') THEN 'D' END,
      CASE WHEN has_table_privilege('tl_account_deleter', c.oid, 'TRUNCATE') THEN 'T' END, CASE WHEN has_table_privilege('tl_account_deleter', c.oid, 'REFERENCES') THEN 'R' END,
      CASE WHEN has_table_privilege('tl_account_deleter', c.oid, 'TRIGGER') THEN 'G' END,
      CASE WHEN EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped AND has_column_privilege('tl_account_deleter', c.oid, a.attnum, 'UPDATE')) THEN '+u' END,
      CASE WHEN EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped AND a.attname <> 'updated_at' AND has_column_privilege('tl_account_deleter', c.oid, a.attnum, 'UPDATE')) THEN '+other' END) AS have) h
  WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p','v','m') AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tl_account_deleter')
    AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid='pg_class'::regclass AND d.objid=c.oid AND d.deptype='e')
    AND h.have <> coalesce(x.have, '');
INSERT INTO _v SELECT 'account deletion: append-only triggers on the protections, revocations and audit tables exist and are enabled', 3 - count(*), NULL FROM pg_trigger t
  WHERE NOT t.tgisinternal AND t.tgenabled = 'O' AND t.tgfoid = to_regprocedure('public.training_append_only()')
    AND (t.tgrelid, t.tgname) IN (('public.account_deletion_protections'::regclass, 'trg_account_deletion_protections_append_only'),
                                  ('public.admin_account_deletion_events'::regclass, 'trg_admin_account_deletion_events_append_only'),
                                  ('public.account_deletion_protection_revocations'::regclass, 'trg_account_deletion_protection_revocations_append_only'));
INSERT INTO _v SELECT 'account deletion: the only column UPDATE grants of tl_account_deleter are updated_at (row locks) and password_reset_tokens.invalidated_at', count(*),
  string_agg(c.relname || '.' || a.attname, ', ') FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
  WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p') AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tl_account_deleter')
    AND has_column_privilege('tl_account_deleter', c.oid, a.attnum, 'UPDATE') AND a.attname <> 'updated_at'
    AND NOT (c.relname = 'password_reset_tokens' AND a.attname = 'invalidated_at');
INSERT INTO _v SELECT 'identity archival (i7f2d4e6a8b0): no foreign key references users; users.id references identity_principals; append-only and users guard triggers enabled',
  (SELECT count(*) FROM pg_constraint c WHERE c.contype = 'f' AND c.confrelid = to_regclass('public.users'))
 + (CASE WHEN EXISTS (SELECT 1 FROM pg_constraint c WHERE c.contype = 'f' AND c.conrelid = to_regclass('public.users') AND c.confrelid = to_regclass('public.identity_principals')) THEN 0 ELSE 1 END)
 + 8 - (SELECT count(*) FROM pg_trigger t WHERE NOT t.tgisinternal AND t.tgenabled = 'O' AND (t.tgrelid::regclass::text, t.tgname) IN (
        ('identity_principals', 'trg_identity_principals_append_only'), ('archived_identities', 'trg_archived_identities_append_only'),
        ('archived_identity_contacts', 'trg_archived_identity_contacts_append_only'), ('retired_login_emails', 'trg_retired_login_emails_append_only'),
        ('users', 'trg_users_10_retired_email_guard'), ('users', 'trg_users_20_create_identity_principal'), ('users', 'trg_users_30_kept_account_guard'), ('users', 'trg_users_40_retire_deleted_login_email'))), NULL;
-- 5. schema / database
INSERT INTO _v SELECT 'tl_app: USAGE but not CREATE on schema public; no CREATE on any other schema; no CREATE/TEMP on the database',
   (CASE WHEN has_schema_privilege('tl_app','public','USAGE') THEN 0 ELSE 1 END) + (CASE WHEN has_schema_privilege('tl_app','public','CREATE') THEN 1 ELSE 0 END)
 + (SELECT count(*) FROM pg_namespace n WHERE n.nspname NOT LIKE 'pg\_temp\_%' AND n.nspname NOT LIKE 'pg\_toast\_temp\_%' AND has_schema_privilege('tl_app', n.oid, 'CREATE'))
 + (CASE WHEN has_database_privilege('tl_app', current_database(), 'CREATE') OR has_database_privilege('tl_app', current_database(), 'TEMP') THEN 1 ELSE 0 END), NULL;
INSERT INTO _v SELECT 'PUBLIC has no CREATE on any schema and no privilege on the database', (SELECT count(*) FROM pg_namespace n WHERE n.nspname NOT LIKE 'pg\_temp\_%' AND n.nspname NOT LIKE 'pg\_toast\_temp\_%' AND EXISTS (SELECT 1 FROM aclexplode(n.nspacl) e WHERE e.grantee=0 AND e.privilege_type='CREATE'))
 + (SELECT count(*) FROM pg_database d WHERE d.datname=current_database() AND EXISTS (SELECT 1 FROM aclexplode(d.datacl) e WHERE e.grantee=0)), NULL;
-- 6. roles and membership (direct and inherited)
INSERT INTO _v SELECT 'tl_app: no special attribute, no membership in any role, cannot SET ROLE to any other role, owns nothing',
   (SELECT count(*) FROM pg_roles WHERE rolname='tl_app' AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls))
 + (SELECT count(*) FROM pg_auth_members WHERE member='tl_app'::regrole)
 + (SELECT count(*) FROM pg_roles r WHERE r.rolname <> 'tl_app' AND r.rolname !~ '^pg_' AND (pg_has_role('tl_app', r.oid, 'MEMBER') OR pg_has_role('tl_app', r.oid, 'SET'))), NULL;
INSERT INTO _v SELECT 'tl_migrator: not superuser, no CREATEROLE/CREATEDB/REPLICATION/BYPASSRLS, inherits and may SET ROLE to tl_owner',
  (SELECT count(*) FROM pg_roles WHERE rolname='tl_migrator' AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls))
 + (CASE WHEN EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member='tl_migrator'::regrole AND m.roleid='tl_owner'::regrole AND m.inherit_option AND m.set_option) THEN 0 ELSE 1 END), NULL;
INSERT INTO _v SELECT 'tl_owner is NOLOGIN and not superuser; the only member of tl_owner is tl_migrator',
  (SELECT count(*) FROM pg_roles WHERE rolname='tl_owner' AND (rolcanlogin OR rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls))
 + (SELECT count(*) FROM pg_auth_members m WHERE m.roleid='tl_owner'::regrole AND m.member <> 'tl_migrator'::regrole), NULL;
INSERT INTO _v SELECT 'tl_bootstrap_authorizer / tl_bootstrap_revoker: no superuser/CREATEROLE/CREATEDB, no membership in any role',
  (SELECT count(*) FROM pg_roles WHERE rolname IN ('tl_bootstrap_authorizer','tl_bootstrap_revoker') AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls))
 + (SELECT count(*) FROM pg_auth_members WHERE member IN ('tl_bootstrap_authorizer'::regrole,'tl_bootstrap_revoker'::regrole)), NULL;
INSERT INTO _v SELECT 'the migrator acts as tl_owner through the per-database role default (ALTER ROLE ... IN DATABASE ... SET role)',
  CASE WHEN EXISTS (SELECT 1 FROM pg_db_role_setting s WHERE s.setdatabase=(SELECT oid FROM pg_database WHERE datname=current_database()) AND s.setrole='tl_migrator'::regrole AND s.setconfig::text LIKE '%role=tl_owner%') THEN 0 ELSE 1 END, NULL;
-- 7. default privileges: no entry for tl_app, none for PUBLIC on tables/sequences, whoever the creating role is
INSERT INTO _v SELECT 'default privileges: no entry grants anything to tl_app; none grants PUBLIC any table or sequence privilege', count(*), string_agg(pg_get_userbyid(d.defaclrole) || ':' || d.defaclobjtype::text, ', ')
  FROM pg_default_acl d WHERE EXISTS (SELECT 1 FROM aclexplode(d.defaclacl) e WHERE e.grantee='tl_app'::regrole)
   OR (d.defaclobjtype IN ('r','S') AND EXISTS (SELECT 1 FROM aclexplode(d.defaclacl) e WHERE e.grantee=0));
-- 8. other indirect paths
INSERT INTO _v SELECT 'no event trigger, no row-level-security policy, no large object', (SELECT count(*) FROM pg_event_trigger) + (SELECT count(*) FROM pg_policy) + (SELECT count(*) FROM pg_largeobject_metadata), NULL;
SELECT CASE WHEN bad = 0 THEN 'PASS' ELSE 'FAIL' END AS result, check_name, CASE WHEN bad = 0 THEN '' ELSE bad || ' offender(s): ' || left(coalesce(detail, ''), 400) END AS detail FROM _v ORDER BY ctid;
DO $$ BEGIN IF EXISTS (SELECT 1 FROM _v WHERE bad <> 0) THEN RAISE EXCEPTION 'PRIVILEGE VERIFICATION FAILED (% check(s))', (SELECT count(*) FROM _v WHERE bad <> 0); END IF; END $$;
