-- TLearn role creation (cluster level). Passwords are passed as psql variables (-v mig_pw=... -v app_pw=... -v auth_pw=... -v rev_pw=...), never written here.
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='tl_owner') THEN
    CREATE ROLE tl_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
  END IF;
END $$;
SELECT format('CREATE ROLE tl_migrator LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', :'mig_pw') WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='tl_migrator') \gexec
SELECT format('CREATE ROLE tl_app LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 40', :'app_pw') WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='tl_app') \gexec
SELECT format('CREATE ROLE tl_bootstrap_authorizer LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 2', :'auth_pw') WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='tl_bootstrap_authorizer') \gexec
SELECT format('CREATE ROLE tl_bootstrap_revoker LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 2', :'rev_pw') WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='tl_bootstrap_revoker') \gexec
-- the migrator may use the owner's privileges by inheritance AND may SET ROLE to it (both are exercised by separate tests)
GRANT tl_owner TO tl_migrator WITH INHERIT TRUE, SET TRUE;
-- Admin account deletion (migration g5d0b2c4e6f8, owner decision D1): dedicated NOLOGIN owner of the three account-deletion SECURITY DEFINER functions.
-- It owns nothing else and is a member of no role; db_roles/30 gives it only the table privileges those functions need.
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='tl_account_deleter') THEN
    CREATE ROLE tl_account_deleter NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;
  END IF;
END $$;
-- tl_owner (and through it the migrator) inherits tl_account_deleter ONLY so that a later migration can replace or drop those functions; it cannot SET ROLE to it.
GRANT tl_account_deleter TO tl_owner WITH INHERIT TRUE, SET FALSE;
