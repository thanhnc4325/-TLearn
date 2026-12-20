# ruff: noqa: F811 -- pytest fixtures (fx) are imported from the deletion test module and used as parameters
"""Identity separation and login archival (migration i7f2d4e6a8b0) against a REAL disposable PostgreSQL database and a throwaway Redis.

Run only through tools/account_cleanup/run_archival_tests.sh (scratch cluster, `scratch_acctdel_*` database marked disposable, app as
tl_app, fixtures as the scratch superuser). Synthetic users only. Nothing here touches DEV.

Proves: archiving removes the LOGIN row only (every historical row, consent, audit, Speaking, capture, AI lineage, other users' data and
course content keep the same principal id and the same content); old access tokens, refresh tokens and reset links stop working; the e-mail
can never register again; the 4 kept accounts and the Primary Admin are protected by the database itself (even for the superuser);
authorised reviewers can still resolve an archived principal; Student/Teacher are refused; repeated runs are idempotent.
"""

import hashlib
import os
import uuid

import asyncpg
import pytest

from app.core import rate_limit
from app.core.config import get_settings
from app.core.security import hash_password
from tests.integration.test_admin_account_deletion_pg import (  # noqa: F401 -- fixtures are imported for pytest
    API,
    BLOCKERS,
    PRIMARY_ADMIN,
    PROTECTED,
    _app_dsn,
    _auth,
    _blocker,
    _client,
    _fresh_engine_and_flag,
    _role_for,
    delta,
    fx,
    mk_user,
    snapshot,
)

pytestmark = pytest.mark.skipif(os.environ.get("TLEARN_SCRATCH_DB_TEST") != "1" or not os.environ.get("ARCHIVAL_REDIS"),
                                reason="disposable scratch DB + throwaway Redis test (run_archival_tests.sh)")

KNOWN_PASSWORD = "Synthetic-Pass-2026!"   # synthetic accounts on the disposable database only
ARCHIVE_TABLES = {"archived_identities", "archived_identity_contacts", "retired_login_emails"}
CONSENTS = {"serviceProcessing": True, "aiTraining": True}


@pytest.fixture(autouse=True)
async def _real_redis_and_limits(monkeypatch):
    """A throwaway Redis (never DEV); a fresh client per test (event loop per test); generous rate limits for the many logins."""
    s = get_settings()
    for name in ("auth_login_max_per_email", "auth_login_max_per_ip", "auth_register_max_per_ip", "auth_forgot_max_per_email",
                 "auth_forgot_max_per_ip", "auth_reset_max_per_ip"):
        monkeypatch.setattr(s, name, 100000)
    monkeypatch.setattr(s, "password_reset_min_response_ms", 0)
    rate_limit._redis = None
    yield
    if rate_limit._redis is not None:
        await rate_limit._redis.aclose()
    rate_limit._redis = None


async def mk_login_user(fx, role: str, *, email: str | None = None) -> tuple[uuid.UUID, str]:
    uid, email = await mk_user(fx, role, email=email)
    await fx.execute("UPDATE public.users SET hashed_password = $2 WHERE id = $1", uid, hash_password(KNOWN_PASSWORD))
    return uid, email


async def ensure_kept(fx) -> dict[str, uuid.UUID]:
    """The 4 kept identities on the disposable DB (synthetic rows, created if absent) with a known password (allowed: only identity
    columns of the Primary Admin are immutable)."""
    out = {}
    for email in PROTECTED:
        uid = await fx.fetchval("SELECT id FROM public.users WHERE email = $1", email)
        if uid is None:
            uid, _ = await mk_user(fx, _role_for(email), email=email)
        await fx.execute("UPDATE public.users SET hashed_password = $2 WHERE id = $1", uid, hash_password(KNOWN_PASSWORD))
        out[email] = uid
    return out


async def content_hashes(fx, exclude: set[str]) -> dict[str, str]:
    tables = [t for t in (await snapshot(fx)) if t not in exclude]
    out = {}
    for t in tables:
        out[t] = await fx.fetchval(f'SELECT md5(coalesce(string_agg(x::text, \'|\' ORDER BY x::text), \'\')) FROM public."{t}" x')
    return out


# k9h4f6a8c0d2 (G-06): the account audit trail GROWS by design when a login is removed, so it is left out of the whole-table content hash
# and checked more strictly instead: every audit row that existed before is byte-identical afterwards, and the new rows are exactly
# `account_deleted` rows for the removed logins.
AUDIT_TABLE = "account_audit_events"


async def audit_mark(fx) -> tuple[int, str]:
    last = await fx.fetchval(f"SELECT coalesce(max(id), 0) FROM public.{AUDIT_TABLE}")
    return last, await fx.fetchval(f"SELECT md5(coalesce(string_agg(x::text, '|' ORDER BY x.id), '')) FROM public.{AUDIT_TABLE} x WHERE x.id <= $1", last)


async def assert_audit_only_appended(fx, mark: tuple[int, str], removed: set) -> None:
    last, digest = mark
    assert await fx.fetchval(f"SELECT md5(coalesce(string_agg(x::text, '|' ORDER BY x.id), '')) FROM public.{AUDIT_TABLE} x WHERE x.id <= $1", last) == digest
    new = await fx.fetch(f"SELECT target_user_id, actions, outcome FROM public.{AUDIT_TABLE} WHERE id > $1", last)
    assert {r["target_user_id"] for r in new} == set(removed) and len(new) == len(removed)
    assert all(r["actions"] == ["account_deleted"] and r["outcome"] == "applied" for r in new)


async def refs_to(fx, principal: uuid.UUID) -> dict[str, int]:
    """Rows of every table whose foreign key points at this principal (catalogue-driven: covers tables added later)."""
    fks = await fx.fetch(
        "SELECT c.conrelid::regclass::text AS tbl, a.attname AS col FROM pg_constraint c"
        " JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]"
        " WHERE c.contype = 'f' AND c.confrelid = 'public.identity_principals'::regclass"
        " AND c.conrelid NOT IN ('public.users'::regclass, 'public.archived_identities'::regclass) ORDER BY 1, 2")
    out = {}
    for r in fks:
        n = await fx.fetchval(f'SELECT count(*) FROM {r["tbl"]} WHERE "{r["col"]}" = $1', principal)
        if n:
            out[f'{r["tbl"]}.{r["col"]}'] = n
    return out


async def archive(c, admin, target, email, op=None):
    return await c.post(f"{API}/users/{target}/archive", headers=_auth(admin, "admin"),
                        json={"confirmEmail": email, "operationId": str(op or uuid.uuid4())})


async def operator_archive(fx, target, email, op=None):
    import json
    return json.loads(await fx.fetchval("SELECT public.operator_archive_login_identity($1, $2, $3)::text", target, email, op or uuid.uuid4()))


async def login(c, email, password=KNOWN_PASSWORD):
    return await c.post("/api/v1/auth/login", json={"email": email, "password": password, "consents": CONSENTS})


def _assert_migrated_to_the_code_head_through(version: str, required: str) -> None:
    """The target database must be migrated to EXACTLY the head of the migration scripts under test, and that head must include
    `required` in its ancestry. (Before 2026-12-13 this was a hard-coded `== "i7f2d4e6a8b0"`, the head when the test was written;
    it went stale - and failed on every correctly migrated database - as soon as j8g3e5f7b9c1 was added.)"""
    from pathlib import Path

    from alembic.script import ScriptDirectory

    scripts = Path(__file__).resolve().parents[2] / "alembic"
    if not (scripts / "versions").is_dir():
        pytest.fail(f"the migration scripts are not mounted at {scripts} (mount backend/alembic read-only into the test container)")
    sd = ScriptDirectory(str(scripts))
    head = sd.get_current_head()
    assert version == head, f"database at {version}, migration scripts head {head}"
    assert required in {r.revision for r in sd.iterate_revisions(head, "base")}, f"{required} is not an ancestor of {head}"


# ===================================================================================== schema shape
async def test_every_historical_foreign_key_references_the_principal_not_the_login_table(fx):
    _assert_migrated_to_the_code_head_through(await fx.fetchval("SELECT version_num FROM alembic_version"), "i7f2d4e6a8b0")
    assert await fx.fetchval("SELECT count(*) FROM pg_constraint WHERE contype = 'f' AND confrelid = 'public.users'::regclass") == 0
    assert await fx.fetchval("SELECT count(*) FROM pg_constraint WHERE contype = 'f' AND confrelid = 'public.identity_principals'::regclass") >= 80
    assert await fx.fetchval("SELECT count(*) FROM public.users u WHERE NOT EXISTS (SELECT 1 FROM public.identity_principals p WHERE p.id = u.id)") == 0
    trg = await fx.fetch("SELECT tgname, tgenabled::text AS e FROM pg_trigger WHERE tgrelid = 'public.users'::regclass AND NOT tgisinternal ORDER BY 1")
    names = [r["tgname"] for r in trg]
    for t in ("trg_users_10_retired_email_guard", "trg_users_20_create_identity_principal", "trg_users_30_kept_account_guard",
              "trg_users_40_retire_deleted_login_email"):
        assert t in names
    assert {r["e"] for r in trg} == {"O"}
    # a new login identity gets its permanent principal automatically
    uid, _ = await mk_user(fx, "student")
    assert await fx.fetchval("SELECT count(*) FROM public.identity_principals WHERE id = $1", uid) == 1


# ===================================================================================== archival keeps history, kills authentication
async def test_archive_removes_only_the_login_and_every_credential_stops_working(fx):
    await ensure_kept(fx)
    admin, _ = await mk_login_user(fx, "admin")
    teacher, _ = await mk_user(fx, "teacher")
    other, _ = await mk_user(fx, "student")
    target, email = await mk_login_user(fx, "student")
    for kind in sorted(BLOCKERS):                  # consent, audit, Speaking, audio, grading, capture proof, synthetic gold, AI lineage, ...
        if not kind.startswith("course_"):
            await _blocker(fx, kind, target, other, teacher)
    # live credentials of the target: an access token, a refresh token in Redis, an open reset link
    async with _client() as c:
        r = await login(c, email)
        assert r.status_code == 200, r.text
        access = r.json()["token"]
        refresh_cookie = r.cookies.get("tlearn_refresh_token")
        assert refresh_cookie
        assert (await c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {access}"})).status_code == 200
    raw_reset = "synthetic-reset-" + uuid.uuid4().hex
    await fx.execute("INSERT INTO public.password_reset_tokens (id, user_id, token_hash, expires_at) VALUES ($1, $2, $3, now() + interval '1 hour')",
                     uuid.uuid4(), target, hashlib.sha256(raw_reset.encode()).hexdigest())
    refs_before = await refs_to(fx, target)
    assert len(refs_before) >= 10, refs_before
    before = await snapshot(fx)
    hashes_before = await content_hashes(fx, {"users", "password_reset_tokens", AUDIT_TABLE} | ARCHIVE_TABLES)
    audit_before = await audit_mark(fx)
    other_row = dict(await fx.fetchrow("SELECT * FROM public.users WHERE id = $1", other))

    async with _client() as c:
        r = await archive(c, admin, target, email)
    body = r.json()
    assert r.status_code == 200 and body["status"] == "archived" and body["replayed"] is False and body["sessionsRevoked"] is True, body

    # exactly the login row went away; the archive records were added; nothing else changed in count OR content
    assert delta(before, await snapshot(fx)) == {"users": -1, "archived_identities": 1, "archived_identity_contacts": 1, "retired_login_emails": 1,
                                                "account_audit_events": 1}   # k9h4f6a8c0d2 (G-06): removing a login writes exactly one account_audit_events row (account_deleted)
    assert await content_hashes(fx, {"users", "password_reset_tokens", AUDIT_TABLE} | ARCHIVE_TABLES) == hashes_before
    await assert_audit_only_appended(fx, audit_before, {target})
    assert await refs_to(fx, target) == refs_before                                    # same principal id everywhere, nothing orphaned
    assert dict(await fx.fetchrow("SELECT * FROM public.users WHERE id = $1", other)) == other_row
    assert await fx.fetchval("SELECT count(*) FROM public.password_reset_tokens WHERE user_id = $1 AND invalidated_at IS NOT NULL", target) == 1
    rec = await fx.fetchrow("SELECT * FROM public.archived_identities WHERE principal_id = $1", target)
    assert rec["archived_via"] == "admin_api" and rec["archived_by"] == admin and rec["original_role"] == "student"
    assert email not in rec["display_label"] and rec["display_label"].startswith("Tài khoản đã lưu trữ · Học viên · ")

    async with _client() as c:
        assert (await c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {access}"})).status_code == 401       # old session
        c.cookies.set("tlearn_refresh_token", refresh_cookie, path="/api/v1/auth")
        assert (await c.post("/api/v1/auth/refresh", json={})).status_code == 401                                      # old refresh token
        c.cookies.clear()
        assert (await c.post("/api/v1/auth/reset-password", json={"token": raw_reset, "newPassword": "Another-Pass-2026!"})).status_code == 400
        assert (await login(c, email)).status_code == 401                                                              # no login
        for variant in (email, email.upper()):
            reg = await c.post("/api/v1/auth/register", json={"email": variant, "password": KNOWN_PASSWORD, "fullName": "SYNTHETIC again",
                                                               "role": "student", "consents": CONSENTS})
            assert reg.status_code == 409, reg.text                                                                     # no re-registration
        resets_before = await fx.fetchval("SELECT count(*) FROM public.password_reset_tokens")
        assert (await c.post("/api/v1/auth/forgot-password", json={"email": email})).status_code == 200                # generic answer
        assert await fx.fetchval("SELECT count(*) FROM public.password_reset_tokens") == resets_before                 # but no recovery link
    # the refresh token was removed from Redis (not merely refused): no key and no session set is left for the principal
    from app.core.rate_limit import get_redis
    assert await get_redis().scard(f"user_refresh:{target}") == 0
    assert await fx.fetchval("SELECT count(*) FROM public.users WHERE lower(email) = lower($1)", email) == 0


async def test_the_database_refuses_re_creating_a_retired_login_even_for_the_superuser(fx):
    admin, _ = await mk_login_user(fx, "admin")
    target, email = await mk_user(fx, "teacher")
    async with _client() as c:
        assert (await archive(c, admin, target, email)).status_code == 200
    for variant in (email, email.upper(), f" {email} "):
        with pytest.raises(asyncpg.RaiseError, match="LOGIN_EMAIL_RETIRED"):
            await mk_user(fx, "teacher", email=variant)
    other, _ = await mk_user(fx, "student")
    with pytest.raises(asyncpg.RaiseError, match="LOGIN_EMAIL_RETIRED"):
        await fx.execute("UPDATE public.users SET email = $2 WHERE id = $1", other, email.upper())
    with pytest.raises(asyncpg.UniqueViolationError):     # the principal id can never be reused either
        await fx.execute("INSERT INTO public.users (id, email, hashed_password, full_name, role) VALUES ($1::uuid, 'x-' || $1::uuid::text || '@acctdel-test.example',"
                         " 'synthetic-not-a-password-hash', 'SYNTHETIC reuse', 'student')", target)


async def test_a_d3_deleted_login_email_is_retired_too(fx):
    admin, _ = await mk_login_user(fx, "admin")
    target, email = await mk_user(fx, "student")
    async with _client() as c:
        d = await c.request("DELETE", f"{API}/users/{target}", headers=_auth(admin, "admin"), json={"confirmEmail": email, "operationId": str(uuid.uuid4())})
        assert d.status_code == 200, d.text
        reg = await c.post("/api/v1/auth/register", json={"email": email, "password": KNOWN_PASSWORD, "fullName": "SYNTHETIC again",
                                                           "role": "student", "consents": CONSENTS})
    assert reg.status_code == 409
    assert await fx.fetchval("SELECT reason FROM public.retired_login_emails WHERE email_sha256 = sha256(convert_to(lower($1), 'UTF8'))", email) == "deleted"


# ===================================================================================== refusals, idempotency, authorisation
async def test_archive_refusals(fx):
    kept = await ensure_kept(fx)
    admin, admin_email = await mk_login_user(fx, "admin")
    target, email = await mk_user(fx, "student")
    before = await snapshot(fx)
    async with _client() as c:
        r_primary = await archive(c, admin, kept[PRIMARY_ADMIN], PRIMARY_ADMIN)
        r_kept = [await archive(c, admin, kept[e], e) for e in PROTECTED if e != PRIMARY_ADMIN]
        r_self = await archive(c, admin, admin, admin_email)
        r_mismatch = await archive(c, admin, target, email.upper())
        r_missing = await archive(c, admin, uuid.uuid4(), "nobody@acctdel-test.example")
    assert r_primary.status_code == 409 and r_primary.json()["message"]["code"] == "PRIMARY_ADMIN"
    assert [(r.status_code, r.json()["message"]["code"]) for r in r_kept] == [(409, "PROTECTED")] * 3
    assert r_self.status_code == 409 and r_self.json()["message"]["code"] == "SELF_DELETE"
    assert r_mismatch.status_code == 400 and r_mismatch.json()["message"]["code"] == "EMAIL_MISMATCH"
    assert r_missing.status_code == 404
    d = delta(before, await snapshot(fx))
    assert set(d) <= {"admin_account_deletion_events"} and d.get("admin_account_deletion_events", 0) >= 4   # refusals audited, nothing removed
    assert await fx.fetchval("SELECT count(*) FROM public.users WHERE email = ANY($1::text[])", list(PROTECTED)) == 4


async def test_archive_is_idempotent_and_operation_ids_cannot_be_reused(fx):
    admin, _ = await mk_login_user(fx, "admin")
    a, a_email = await mk_user(fx, "student")
    b, b_email = await mk_user(fx, "student")
    op = uuid.uuid4()
    async with _client() as c:
        first = await archive(c, admin, a, a_email, op)
        replay = await archive(c, admin, a, a_email, op)
        again = await archive(c, admin, a, a_email)
        reused = await archive(c, admin, b, b_email, op)
    assert first.json()["status"] == "archived" and first.json()["replayed"] is False
    assert replay.status_code == 200 and replay.json()["status"] == "archived" and replay.json()["replayed"] is True
    assert again.status_code == 200 and again.json()["status"] == "already_archived"
    assert reused.status_code == 409
    assert await fx.fetchval("SELECT count(*) FROM public.archived_identities WHERE principal_id = $1", a) == 1
    assert await fx.fetchval("SELECT count(*) FROM public.users WHERE id = $1", b) == 1


async def test_student_and_teacher_are_refused_and_reviewers_can_resolve_history(fx):
    admin, _ = await mk_login_user(fx, "admin")
    student, _ = await mk_user(fx, "student")
    teacher, _ = await mk_user(fx, "teacher")
    target, email = await mk_user(fx, "student")
    async with _client() as c:
        for uid, role in ((student, "student"), (teacher, "teacher")):
            h = _auth(uid, role)
            assert (await c.post(f"{API}/users/{target}/archive", headers=h, json={"confirmEmail": email, "operationId": str(uuid.uuid4())})).status_code == 403
            assert (await c.get(f"{API}/archived-identities", headers=h)).status_code == 403
            assert (await c.get(f"{API}/archived-identities/{target}/provenance", headers=h)).status_code == 403
        assert (await archive(c, admin, target, email)).status_code == 200
        listing = await c.get(f"{API}/archived-identities", headers=_auth(admin, "admin"))
        prov = await c.get(f"{API}/archived-identities/{target}/provenance", headers=_auth(admin, "admin"))
    assert listing.status_code == 200 and email not in listing.text
    item = next(i for i in listing.json()["items"] if i["principalId"] == str(target))
    assert item["originalRole"] == "student" and item["archivedVia"] == "admin_api"
    assert prov.status_code == 200 and prov.json()["email"] == email and prov.json()["archivedBy"] == str(admin)
    # the historical audit trail is still readable and still names the same principal
    assert await fx.fetchval("SELECT count(*) FROM public.archived_identities a JOIN public.identity_principals p ON p.id = a.principal_id WHERE a.principal_id = $1", target) == 1


# ===================================================================================== database protections (independent of the API)
async def test_kept_accounts_and_primary_admin_are_protected_by_the_database_even_for_the_superuser(fx):
    kept = await ensure_kept(fx)
    for email, uid in kept.items():
        with pytest.raises(asyncpg.RaiseError, match="KEPT_ACCOUNT_UNDELETABLE"):
            await fx.execute("DELETE FROM public.users WHERE id = $1", uid)
    primary = kept[PRIMARY_ADMIN]
    for stmt in ("UPDATE public.users SET role = 'teacher' WHERE id = $1", "UPDATE public.users SET is_active = false WHERE id = $1",
                 "UPDATE public.users SET account_status = 'pending_activation' WHERE id = $1",
                 "UPDATE public.users SET email = 'admin2@tlearn.edu.vn' WHERE id = $1"):
        with pytest.raises(asyncpg.RaiseError, match="PRIMARY_ADMIN_IMMUTABLE"):
            await fx.execute(stmt, primary)
    row = await fx.fetchrow("SELECT role::text AS role, is_active, account_status::text AS st FROM public.users WHERE id = $1", primary)
    assert (row["role"], row["is_active"]) == ("admin", True)
    for email, uid in kept.items():
        r = await operator_archive(fx, uid, email)
        assert r["status"] == "protected", r
    with pytest.raises(asyncpg.CheckViolationError):
        await fx.execute("INSERT INTO public.retired_login_emails (email_sha256, reason) VALUES (sha256(convert_to($1, 'UTF8')), 'archived')", PRIMARY_ADMIN)
    for stmt in ("DELETE FROM public.identity_principals WHERE id = $1", "UPDATE public.identity_principals SET created_at = now() WHERE id = $1"):
        with pytest.raises(asyncpg.PostgresError, match="append-only|append_only|APPEND"):
            await fx.execute(stmt, primary)


async def test_runtime_role_cannot_reach_sealed_data_or_maintenance_entry(fx):
    target, email = await mk_user(fx, "student")
    assert (await operator_archive(fx, target, email))["status"] == "archived"
    app_conn = await asyncpg.connect(_app_dsn())
    try:
        assert await app_conn.fetchval("SELECT current_user") == "tl_app"
        assert await app_conn.fetchval("SELECT count(*) FROM public.archived_identities WHERE principal_id = $1", target) == 1   # read only
        for stmt in ("SELECT * FROM public.archived_identity_contacts",
                     f"SELECT public.operator_archive_login_identity('{uuid.uuid4()}'::uuid, 'x', gen_random_uuid())",
                     f"SELECT public.account_archive_execute(NULL, '{uuid.uuid4()}'::uuid, 'x', gen_random_uuid(), 'operator')",
                     "INSERT INTO public.archived_identities (principal_id, original_role, display_label, archived_via, operation_id)"
                     f" VALUES ('{target}'::uuid, 'student', 'x', 'operator', gen_random_uuid())",
                     "INSERT INTO public.retired_login_emails (email_sha256, reason) VALUES (sha256('x'::bytea), 'archived')",
                     "UPDATE public.identity_principals SET created_at = created_at WHERE false",
                     "DELETE FROM public.users WHERE false", "DELETE FROM public.identity_principals WHERE false"):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await app_conn.execute(stmt)
        # INSERT on identity_principals is intended: registration runs the users BEFORE INSERT trigger as tl_app (append-only afterwards)
        assert await app_conn.fetchval("SELECT has_table_privilege('public.identity_principals', 'INSERT')") is True
    finally:
        await app_conn.close()
    fns = await fx.fetch(
        "SELECT p.proname, pg_get_userbyid(p.proowner) AS owner, p.prosecdef, p.proconfig, has_function_privilege('tl_app', p.oid, 'EXECUTE') AS app"
        " FROM pg_proc p WHERE p.proname IN ('account_archive_execute', 'admin_archive_login_identity', 'operator_archive_login_identity',"
        " 'admin_archived_identity_provenance') ORDER BY 1")
    assert [(r["proname"], r["owner"], r["prosecdef"], r["app"]) for r in fns] == [
        ("account_archive_execute", "tl_account_deleter", True, False), ("admin_archive_login_identity", "tl_account_deleter", True, True),
        ("admin_archived_identity_provenance", "tl_account_deleter", True, True), ("operator_archive_login_identity", "tl_account_deleter", True, False)]
    assert all(r["proconfig"] == ["search_path=pg_catalog, public"] for r in fns)
    assert await fx.fetchval("SELECT count(*) FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'"
                             " AND (has_table_privilege('tl_app', c.oid, 'DELETE') OR has_table_privilege('tl_app', c.oid, 'TRUNCATE'))") == 0


# ===================================================================================== end state: exactly four login identities
async def test_zz_operator_archives_every_other_login_leaving_exactly_the_four_kept(fx):
    """Runs last: the same procedure as DEV phase D, on the disposable DB. Afterwards the login table holds exactly the 4 kept rows."""
    kept = await ensure_kept(fx)
    kept_rows = {r["id"]: dict(r) for r in await fx.fetch("SELECT * FROM public.users WHERE email = ANY($1::text[])", list(PROTECTED))}
    others = await fx.fetch("SELECT id, email FROM public.users WHERE NOT (email = ANY($1::text[])) ORDER BY created_at, id", list(PROTECTED))
    assert others, "nothing to archive"
    before = await snapshot(fx)
    hashes_before = await content_hashes(fx, {"users", "password_reset_tokens", AUDIT_TABLE} | ARCHIVE_TABLES)
    audit_before = await audit_mark(fx)
    ops = {}
    for r in others:
        ops[r["id"]] = uuid.uuid4()
        res = await operator_archive(fx, r["id"], r["email"], ops[r["id"]])
        assert res["status"] == "archived", (r["email"], res)
    after = await snapshot(fx)
    assert await fx.fetchval("SELECT count(*) FROM public.users") == 4
    assert {r["email"] for r in await fx.fetch("SELECT email FROM public.users")} == set(PROTECTED)
    assert {r["id"]: dict(r) for r in await fx.fetch("SELECT * FROM public.users")} == kept_rows             # the 4 rows are byte-identical
    d = delta(before, after)
    assert d.pop("users") == -len(others) and d.pop("archived_identities") == len(others) and d.pop("archived_identity_contacts") == len(others)
    assert d.pop("account_audit_events") == len(others)   # k9h4f6a8c0d2 (G-06): removing a login writes exactly one row per archived login, account_audit_events (account_deleted)
    assert 0 <= d.pop("retired_login_emails", 0) <= len(others) and d == {}
    assert await content_hashes(fx, {"users", "password_reset_tokens", AUDIT_TABLE} | ARCHIVE_TABLES) == hashes_before
    await assert_audit_only_appended(fx, audit_before, {r["id"] for r in others})
    assert await fx.fetchval("SELECT count(*) FROM public.archived_identities a WHERE a.principal_id = ANY($1::uuid[]) AND a.archived_via = 'operator'"
                             " AND a.archived_by IS NULL", list(ops)) == len(others)
    # repeated cleanup: same operation ids replay, new ones answer already_archived; nothing changes
    for pid, op in list(ops.items())[:5]:
        assert (await operator_archive(fx, pid, "ignored@acctdel-test.example", op))["replayed"] is True
        assert (await operator_archive(fx, pid, "ignored@acctdel-test.example"))["status"] == "already_archived"
    assert await snapshot(fx) == after
    # the 4 kept still log in and use their sessions
    async with _client() as c:
        for email in PROTECTED:
            r = await login(c, email)
            assert r.status_code == 200, (email, r.text)
            me = await c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {r.json()['token']}"})
            assert me.status_code == 200 and me.json()["email"] == email
    assert set(kept.values()) == set(kept_rows)
