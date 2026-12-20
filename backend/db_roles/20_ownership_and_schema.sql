-- TLearn ownership transfer and database/schema privileges (Day 5H design, Day 5M split). Idempotent. Run as a superuser on ONE database; then 30_privilege_policy.sql.
-- This file grants tl_app NOTHING on tables, sequences or functions (that is the policy's job); it only gives CONNECT and schema USAGE.
-- Used for the initial split AND for post-migration normalization.
-- 1. ownership: database, tables/views/matviews/sequences (non-extension, non-identity), enum/domain types, non-extension functions/procedures
SELECT format('ALTER DATABASE %I OWNER TO tl_owner', current_database()) \gexec
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT c.oid, c.relkind FROM pg_class c
            WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p','v','m')
              AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid=c.oid AND d.deptype='e')
              AND pg_get_userbyid(c.relowner) <> 'tl_owner' ORDER BY c.relkind, c.relname LOOP
    EXECUTE format('ALTER %s %s OWNER TO tl_owner', CASE r.relkind WHEN 'v' THEN 'VIEW' WHEN 'm' THEN 'MATERIALIZED VIEW' ELSE 'TABLE' END, r.oid::regclass);
  END LOOP;
  FOR r IN SELECT c.oid FROM pg_class c
            WHERE c.relnamespace='public'::regnamespace AND c.relkind='S'
              AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid=c.oid AND d.deptype IN ('e','i'))
              AND pg_get_userbyid(c.relowner) <> 'tl_owner' LOOP
    EXECUTE format('ALTER SEQUENCE %s OWNER TO tl_owner', r.oid::regclass);
  END LOOP;
  FOR r IN SELECT t.oid FROM pg_type t
            WHERE t.typnamespace='public'::regnamespace AND t.typtype IN ('e','d')
              AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid=t.oid AND d.deptype='e')
              AND pg_get_userbyid(t.typowner) <> 'tl_owner' LOOP
    EXECUTE format('ALTER TYPE %s OWNER TO tl_owner', r.oid::regtype);
  END LOOP;
  FOR r IN SELECT p.oid, p.prokind FROM pg_proc p
            WHERE p.pronamespace='public'::regnamespace AND p.prokind IN ('f','p')
              AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid=p.oid AND d.deptype='e')
              AND pg_get_userbyid(p.proowner) <> 'tl_owner'
              AND p.oid IS DISTINCT FROM to_regprocedure('public.account_deletion_assess(uuid)')
              AND p.oid IS DISTINCT FROM to_regprocedure('public.admin_account_deletion_check(uuid,uuid)')
              AND p.oid IS DISTINCT FROM to_regprocedure('public.admin_delete_user_account(uuid,uuid,text,uuid)')
              AND p.oid IS DISTINCT FROM to_regprocedure('public.admin_account_deletion_record_refusal(uuid,uuid,text,uuid)')
              AND p.oid IS DISTINCT FROM to_regprocedure('public.account_archive_execute(uuid,uuid,text,uuid,text)')
              AND p.oid IS DISTINCT FROM to_regprocedure('public.admin_archive_login_identity(uuid,uuid,text,uuid)')
              AND p.oid IS DISTINCT FROM to_regprocedure('public.operator_archive_login_identity(uuid,text,uuid)')
              AND p.oid IS DISTINCT FROM to_regprocedure('public.admin_archived_identity_provenance(uuid,uuid)') LOOP
    EXECUTE format('ALTER %s %s OWNER TO tl_owner', CASE r.prokind WHEN 'p' THEN 'PROCEDURE' ELSE 'FUNCTION' END, r.oid::regprocedure);
  END LOOP;
END $$;
-- 1b. admin account deletion + identity archival (migrations g5d0b2c4e6f8 + h6e1c3d5f7a9 + i7f2d4e6a8b0, owner decision D1): the eight functions belong to the dedicated NOLOGIN role tl_account_deleter
--     (db_roles/10), never to tl_owner. Fail closed if the role is missing while the functions exist.
DO $$
DECLARE f regprocedure;
BEGIN
  FOREACH f IN ARRAY ARRAY[to_regprocedure('public.account_deletion_assess(uuid)'), to_regprocedure('public.admin_account_deletion_check(uuid,uuid)'),
                           to_regprocedure('public.admin_delete_user_account(uuid,uuid,text,uuid)'),
                           to_regprocedure('public.admin_account_deletion_record_refusal(uuid,uuid,text,uuid)'),
                           to_regprocedure('public.account_archive_execute(uuid,uuid,text,uuid,text)'),
                           to_regprocedure('public.admin_archive_login_identity(uuid,uuid,text,uuid)'),
                           to_regprocedure('public.operator_archive_login_identity(uuid,text,uuid)'),
                           to_regprocedure('public.admin_archived_identity_provenance(uuid,uuid)')] LOOP
    CONTINUE WHEN f IS NULL;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tl_account_deleter') THEN
      RAISE EXCEPTION 'role tl_account_deleter is missing: run 10_create_roles.sql first (function % keeps its owner)', f;
    END IF;
    EXECUTE format('ALTER FUNCTION %s OWNER TO tl_account_deleter', f);
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tl_account_deleter') THEN EXECUTE 'GRANT USAGE ON SCHEMA public TO tl_account_deleter'; END IF;
END $$;
-- 2. database and schema privileges
SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database()) \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO tl_app, tl_migrator, tl_bootstrap_authorizer, tl_bootstrap_revoker', current_database()) \gexec
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO tl_app, tl_bootstrap_authorizer, tl_bootstrap_revoker;
