# Role split and least-privilege policy (Day 5M)

Design artefacts and scripts for the PostgreSQL role split. **Nothing here has been applied to any real database.** Applying them to Dev/Staging/UAT needs a separate approval,
a fresh backup and a dress rehearsal on a restore of that environment's own backup (see `docs/TLEARN_DAY5J_PHASE_E_REAL_ROLE_SPLIT_PLAN.md`).

| File | Run as | Purpose |
|---|---|---|
| `10_create_roles.sql` | superuser, once per cluster | `tl_owner` (NOLOGIN), `tl_migrator`, `tl_app`, `tl_bootstrap_authorizer`, `tl_bootstrap_revoker`; passwords by `psql -v`, never in the file |
| `20_ownership_and_schema.sql` | superuser, once per database | ownership to `tl_owner`; database/schema privileges; **no** table/sequence/function grants for `tl_app` |
| `30_privilege_policy.sql` | superuser, after every migration that adds a table | per-table policy (54 mutable SIU, 9 append-only SI, R-02 table S, `alembic_version` none), no sequence privileges, EXECUTE only on the helper functions, **no default privileges** for `tl_app`; aborts on an unclassified table |
| `40_verify_privileges.sql` | `tl_migrator` or superuser | fail-closed gate (23 checks: ownership, privileges, PUBLIC, defaults, SECURITY DEFINER inventory, membership, role attributes) |
| `env/env.{postgres,app,migrator}.example` | – | the three environment files with no secrets (copy to `.env.postgres`, `.env.app`, `.env.migrator`; those names are git-ignored) |

After the roles exist, once per database: `ALTER ROLE tl_migrator IN DATABASE <db> SET role = 'tl_owner';`
Order of a release: backup -> `alembic upgrade head` as `tl_migrator` -> `30_privilege_policy.sql` -> `40_verify_privileges.sql` (non-zero exit blocks the release).
