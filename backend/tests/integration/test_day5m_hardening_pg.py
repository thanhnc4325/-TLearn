"""Day 5M: R-02 bootstrap authorization, baseline freeze, least-privilege role split and the Admin-actor rule, against an ISOLATED throw-away PostgreSQL server.

SAFETY: runs only when D5M_TEMPLATE_DB is set and every DSN points at the host tlearn-day5m-scratch-pg (the dedicated container on its own internal docker
network). Each test clones the fully built template database (migrations to head + role split + privilege policy) into scratch_d5m_h_*; it never connects to
dev / staging / UAT / production. All data is synthetic. The application code path is the REAL service (`bootstrap_baseline`) running as the REAL role `tl_app`.

Environment: D5M_DSN_SUPER / _APP / _MIG / _AUTH / _REV are DSN templates containing `{db}`; D5M_TEMPLATE_DB names the prepared template.
"""
import asyncio
import os
import uuid
from urllib.parse import urlparse

import asyncpg
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.security import hash_password
from app.db.superuser_guard import UnsafeDatabaseIdentityError, enforce_database_identity
from app.models.ai_registry import AiModel, AiModelStatusEvent, AiModelVersion
from app.models.enums import AiEvaluationStatus, UserRole
from app.models.user import User
from app.services.ai.model_registry import service as reg
from app.services.ai.model_registry.lifecycle import TransitionError

TEMPLATE = os.environ.get("D5M_TEMPLATE_DB")
HOST = "tlearn-day5m-scratch-pg"
DSNS = {k: os.environ.get(f"D5M_DSN_{k}") for k in ("SUPER", "APP", "MIG", "AUTH", "REV")}
pytestmark = pytest.mark.skipif(
    not (TEMPLATE and all(DSNS.values()) and all(urlparse(v).hostname == HOST for v in DSNS.values())),
    reason="needs the isolated Day-5M scratch server and a prepared template (D5M_TEMPLATE_DB, D5M_DSN_*)",
)

H64 = "e" * 64
_LOOP = asyncio.new_event_loop()


def dsn(role: str, db: str) -> str:
    assert db.startswith("scratch_d5m_h_") or db == "postgres" or db == TEMPLATE
    return DSNS[role].format(db=db)


@pytest.fixture
async def clone():
    """A private copy of the prepared template, with the migrator's role default set for the copy; dropped afterwards."""
    name = f"scratch_d5m_h_{uuid.uuid4().hex[:10]}"
    c = await asyncpg.connect(dsn("SUPER", "postgres"))
    try:
        await c.execute(f'CREATE DATABASE "{name}" TEMPLATE "{TEMPLATE}" OWNER tl_owner')
        await c.execute(f"ALTER ROLE tl_migrator IN DATABASE \"{name}\" SET role = 'tl_owner'")
        # CREATE DATABASE ... TEMPLATE does not copy the database-level ACL: re-apply the same grants as 20_ownership_and_schema.sql section 2
        await c.execute(f'REVOKE ALL ON DATABASE "{name}" FROM PUBLIC')
        await c.execute(f'GRANT CONNECT ON DATABASE "{name}" TO tl_app, tl_migrator, tl_bootstrap_authorizer, tl_bootstrap_revoker')
    finally:
        await c.close()
    yield name
    c = await asyncpg.connect(dsn("SUPER", "postgres"))
    try:
        await c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    finally:
        await c.close()


async def q(role: str, db: str, sql: str, *args):
    c = await asyncpg.connect(dsn(role, db))
    try:
        return await c.fetch(sql, *args)
    finally:
        await c.close()


async def x(role: str, db: str, sql: str, *args):
    c = await asyncpg.connect(dsn(role, db))
    try:
        return await c.execute(sql, *args)
    finally:
        await c.close()


async def denied(role: str, db: str, sql: str, *args) -> str:
    """The statement must fail with insufficient_privilege (42501) -- returns the server message."""
    with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError) as exc:
        await x(role, db, sql, *args)
    return str(exc.value)


async def refused(role: str, db: str, sql: str, *args) -> str:
    """The statement must fail for ANY database reason (guard trigger, constraint, privilege)."""
    with pytest.raises(asyncpg.PostgresError) as exc:
        await x(role, db, sql, *args)
    return str(exc.value)


def app_session(db: str):
    engine = create_async_engine(dsn("APP", db).replace("postgresql://", "postgresql+asyncpg://"))
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def make_user(s, role: UserRole, *, active: bool = True) -> User:
    u = User(email=f"{role.value}-{uuid.uuid4().hex[:8]}@example.invalid", hashed_password=hash_password("pw-for-scratch-db-1"), full_name=role.value, role=role, is_active=active)
    s.add(u)
    await s.commit()
    return u


def key_and_ref() -> tuple[str, str]:
    from app.services.ai.model_registry.service import slugify

    tag = get_settings().ollama_chat_model
    return slugify(tag), tag


async def authorize(db: str, *, key=None, ref=None, digest=H64, reference="CR-D5M-1") -> uuid.UUID:
    k, r = key_and_ref()
    rows = await q("AUTH", db, "insert into ai_bootstrap_authorizations (model_key, artifact_ref, artifact_digest, approval_reference, operator_note) values ($1,$2,$3,$4,'synthetic') returning id",
                   key or k, ref or r, digest, reference)
    return rows[0][0]


async def auth_row(db: str, aid):
    return (await q("SUPER", db, "select * from ai_bootstrap_authorizations where id=$1", aid))[0]


async def model_count(db: str) -> int:
    return (await q("SUPER", db, "select count(*) from ai_models"))[0][0]


# ================================================================================================================= B1: the application role cannot touch authorizations
async def test_b1_tl_app_cannot_create_modify_delete_or_empower_itself(clone):
    db = clone
    ins = "insert into ai_bootstrap_authorizations (model_key, artifact_ref, artifact_digest, approval_reference, operator_note) values ('k','r',$1,'x','n')"
    assert "permission denied" in await denied("APP", db, ins, H64)  # self-authorization
    aid = await authorize(db)
    assert "permission denied" in await denied("APP", db, "update ai_bootstrap_authorizations set revoked_at = now(), revoked_by = 'x' where id = $1", aid)  # sabotage / revoke
    assert "permission denied" in await denied("APP", db, "update ai_bootstrap_authorizations set artifact_digest = $2 where id = $1", aid, "f" * 64)  # change after creation
    assert "permission denied" in await denied("APP", db, "delete from ai_bootstrap_authorizations")
    assert "permission denied" in await denied("APP", db, "truncate ai_bootstrap_authorizations")
    assert len(await q("APP", db, "select id from ai_bootstrap_authorizations where id=$1", aid)) == 1  # SELECT is allowed (D3)
    # tl_app cannot give itself privileges: it neither owns the table nor holds a grant option
    for stmt in ("grant all on ai_bootstrap_authorizations to tl_app", "grant insert, update on ai_bootstrap_authorizations to tl_app"):
        try:  # PostgreSQL answers a GRANT without grant option with a WARNING (or an error); either way NOTHING may change
            await x("APP", db, stmt)
        except asyncpg.PostgresError:
            pass
    assert not (await q("SUPER", db, "select has_table_privilege('tl_app','ai_bootstrap_authorizations','INSERT') or has_table_privilege('tl_app','ai_bootstrap_authorizations','UPDATE')"))[0][0]
    await denied("APP", db, "alter table ai_bootstrap_authorizations disable trigger all")  # (owner-only; also the superuser-only 'ALL' form)
    await denied("APP", db, "alter table ai_bootstrap_authorizations disable trigger ai_bootstrap_auth_guard")
    await denied("APP", db, "drop trigger ai_model_versions_bootstrap_consume on ai_model_versions")
    await denied("APP", db, "create table d5m_tl_app_probe (x int)")
    await denied("APP", db, "create function d5m_probe() returns int language sql as 'select 1'")
    await denied("APP", db, "set role tl_owner")
    await denied("APP", db, "grant tl_owner to tl_app")
    await denied("APP", db, "create role d5m_x")
    await denied("APP", db, "set session_replication_role = replica")  # the superuser-only bypass of every trigger
    await denied("APP", db, "alter database \"%s\" owner to tl_app" % db)


async def test_b1b_inherited_and_public_paths_do_not_reach_the_authorization_table(clone):
    db = clone
    rows = await q("SUPER", db, """
      select (select count(*) from pg_auth_members where member = 'tl_app'::regrole) as memberships,
             (select count(*) from pg_roles r where r.rolname <> 'tl_app' and r.rolname !~ '^pg_' and (pg_has_role('tl_app', r.oid, 'MEMBER') or pg_has_role('tl_app', r.oid, 'SET'))) as reachable_roles,
             has_table_privilege('tl_app', 'ai_bootstrap_authorizations', 'INSERT') as can_insert, has_table_privilege('tl_app', 'ai_bootstrap_authorizations', 'UPDATE') as can_update,
             has_table_privilege('tl_app', 'ai_bootstrap_authorizations', 'DELETE') as can_delete, has_table_privilege('tl_app', 'ai_bootstrap_authorizations', 'TRUNCATE') as can_truncate,
             (select count(*) from aclexplode((select relacl from pg_class where oid = 'ai_bootstrap_authorizations'::regclass)) e where e.grantee = 0) as public_grants,
             (select count(*) from aclexplode((select proacl from pg_proc where proname = 'ai_bootstrap_consume')) e where e.grantee in (0, 'tl_app'::regrole)) as consume_exec_grants""")
    r = rows[0]
    assert (r["memberships"], r["reachable_roles"], r["can_insert"], r["can_update"], r["can_delete"], r["can_truncate"], r["public_grants"], r["consume_exec_grants"]) == (0, 0, False, False, False, False, 0, 0)
    # the SECURITY DEFINER consume function cannot be called directly (it is a trigger function) by the application
    msg = await denied("APP", db, "select ai_bootstrap_consume()")
    assert "permission denied" in msg


# ================================================================================================================= B2: authorizer / revoker / database-recorded identity
async def test_b2_authorizer_rights_forged_identity_overwritten_one_open_at_a_time(clone):
    db = clone
    aid = await authorize(db)
    row = await auth_row(db, aid)
    assert row["authorized_by"] == "tl_bootstrap_authorizer" and row["consumed_at"] is None and row["revoked_at"] is None
    assert row["model_key"] and row["artifact_ref"] and row["artifact_digest"] and row["approval_reference"] and row["authorized_at"]
    # a second OPEN authorization is refused (unique index), a forged identity is overwritten by the database
    assert "uq_ai_bootstrap_one_open" in await refused("AUTH", db, "insert into ai_bootstrap_authorizations (model_key, artifact_ref, artifact_digest, approval_reference, operator_note) values ('k2','r2',$1,'x','n')", H64)
    await x("REV", db, "update ai_bootstrap_authorizations set revoked_at = '2001-01-01', revoked_by = 'forged' where id = $1", aid)
    revoked = await auth_row(db, aid)
    assert revoked["revoked_by"] == "tl_bootstrap_revoker" and revoked["revoked_at"].year >= 2026, "the database overwrote the forged revocation identity and time"
    second = await q("AUTH", db, "insert into ai_bootstrap_authorizations (model_key, artifact_ref, artifact_digest, approval_reference, operator_note, authorized_by, authorized_at) "
                                 "values ('k2','r2',$1,'x','n','forged','2001-01-01') returning authorized_by, authorized_at", H64)
    assert second[0]["authorized_by"] == "tl_bootstrap_authorizer" and second[0]["authorized_at"].year >= 2026
    # authorizer: no UPDATE / DELETE / TRUNCATE; cannot create an authorization that is already closed
    await denied("AUTH", db, "update ai_bootstrap_authorizations set operator_note = 'x'")
    await denied("AUTH", db, "delete from ai_bootstrap_authorizations")
    await denied("AUTH", db, "truncate ai_bootstrap_authorizations")
    assert "must be open" in await refused("SUPER", db, "insert into ai_bootstrap_authorizations (model_key, artifact_ref, artifact_digest, approval_reference, operator_note, revoked_at, revoked_by) values ('k3','r3',$1,'x','n', now(), 'x')", H64)


async def test_b2b_revoker_may_only_revoke_and_closed_rows_are_immutable_even_for_a_superuser(clone):
    db = clone
    aid = await authorize(db)
    await denied("REV", db, "update ai_bootstrap_authorizations set artifact_digest = $2 where id = $1", aid, "f" * 64)
    await denied("REV", db, "insert into ai_bootstrap_authorizations (model_key, artifact_ref, artifact_digest, approval_reference, operator_note) values ('k','r',$1,'x','n')", H64)
    await denied("REV", db, "delete from ai_bootstrap_authorizations")
    await x("REV", db, "update ai_bootstrap_authorizations set revoked_at = now(), revoked_by = 'x' where id = $1", aid)
    assert "closed bootstrap authorization is immutable" in await refused("SUPER", db, "update ai_bootstrap_authorizations set operator_note = 'tamper' where id = $1", aid)
    assert "append-only" in await refused("SUPER", db, "delete from ai_bootstrap_authorizations where id = $1", aid)
    assert "TRUNCATE is not allowed" in await refused("SUPER", db, "truncate ai_bootstrap_authorizations")
    aid2 = await authorize(db, reference="CR-2")
    assert "only consumption or revocation may change" in await refused("SUPER", db, "update ai_bootstrap_authorizations set artifact_digest = $2 where id = $1", aid2, "f" * 64)


# ================================================================================================================= B3 + E1: the real service as tl_app
async def test_b3_bootstrap_without_authorization_is_refused_and_changes_nothing(clone):
    db = clone
    engine, S = app_session(db)
    try:
        async with S() as s:
            admin = await make_user(s, UserRole.ADMIN)
            before = await model_count(db)
            with pytest.raises(TransitionError) as exc:
                await reg.bootstrap_baseline(s, actor=admin, installed_digest=H64)
            assert exc.value.code == "bootstrap_not_authorized"
        assert await model_count(db) == before and (await q("SUPER", db, "select count(*) from ai_model_versions"))[0][0] == 0
    finally:
        await engine.dispose()


async def test_b3_bootstrap_with_a_matching_authorization_records_the_admin_and_is_consumed_once(clone):
    db = clone
    aid = await authorize(db)
    engine, S = app_session(db)
    try:
        async with S() as s:
            admin = await make_user(s, UserRole.ADMIN)
            v = await reg.bootstrap_baseline(s, actor=admin, installed_digest=H64)
            assert v.bootstrap and v.is_baseline and v.status.value == "active" and v.evaluation_status == AiEvaluationStatus.NOT_EVALUATED and v.passed_run_id is None
            row = await auth_row(db, aid)
            assert row["consumed_version_id"] == v.id and row["consumed_actor"] == admin.id, "the authenticated Admin id is recorded in the authorization"
            assert row["consumed_by"] == "tl_app" and row["consumed_at"] is not None
            ev = (await s.scalars(select(AiModelStatusEvent).where(AiModelStatusEvent.version_id == v.id))).all()
            assert len(ev) == 1 and ev[0].actor_user_id == admin.id, "the registry audit event carries the same actor, written in the same transaction"
            # replay: the consumed authorization cannot serve a second bootstrap; the service refuses first, the database would refuse next
            with pytest.raises(TransitionError) as exc:
                await reg.bootstrap_baseline(s, actor=admin, installed_digest=H64)
            assert exc.value.code == "already_bootstrapped"
        assert (await q("SUPER", db, "select count(*) from ai_model_versions where bootstrap"))[0][0] == 1
    finally:
        await engine.dispose()


@pytest.mark.parametrize("what", ["model_key", "artifact_ref", "digest"])
async def test_b3_a_mismatching_authorization_is_refused_and_stays_open(clone, what):
    db = clone
    kw = {"model_key": dict(key="some-other-model"), "artifact_ref": dict(ref="another:tag"), "digest": dict(digest="0" * 64)}[what]
    aid = await authorize(db, **kw)
    engine, S = app_session(db)
    try:
        async with S() as s:
            admin = await make_user(s, UserRole.ADMIN)
            with pytest.raises(TransitionError) as exc:
                await reg.bootstrap_baseline(s, actor=admin, installed_digest=H64)
            assert exc.value.code == "bootstrap_not_authorized"
        row = await auth_row(db, aid)
        assert row["consumed_at"] is None and row["revoked_at"] is None, "a refused bootstrap leaves the authorization open"
    finally:
        await engine.dispose()


async def test_b3_digest_prefix_is_equivalent_and_a_revoked_authorization_is_not_usable(clone):
    db = clone
    aid = await authorize(db, digest="sha256:" + H64)
    engine, S = app_session(db)
    try:
        async with S() as s:
            admin = await make_user(s, UserRole.ADMIN)
            await x("REV", db, "update ai_bootstrap_authorizations set revoked_at = now(), revoked_by = 'x' where id = $1", aid)
            with pytest.raises(TransitionError) as exc:
                await reg.bootstrap_baseline(s, actor=admin, installed_digest=H64)
            assert exc.value.code == "bootstrap_not_authorized", "revoked"
            await authorize(db, digest="sha256:" + H64, reference="CR-3")  # operator re-authorizes (prefixed form), the service reads the bare digest
            await s.refresh(admin)  # the service rolled back (expiring the ORM object), as it does at the end of a failed request
            v = await reg.bootstrap_baseline(s, actor=admin, installed_digest=H64)
            assert v.bootstrap
    finally:
        await engine.dispose()


@pytest.mark.parametrize("who", ["student", "teacher", "inactive_admin", "demoted_admin"])
async def test_e1_only_an_active_admin_may_bootstrap(clone, who):
    db = clone
    aid = await authorize(db)
    engine, S = app_session(db)
    try:
        async with S() as s:
            if who == "student":
                actor = await make_user(s, UserRole.STUDENT)
            elif who == "teacher":
                actor = await make_user(s, UserRole.TEACHER)
            elif who == "inactive_admin":
                actor = await make_user(s, UserRole.ADMIN, active=False)
            else:  # authenticated as Admin a moment ago; the database no longer says so
                actor = await make_user(s, UserRole.ADMIN)
                await x("SUPER", db, "update users set role = 'teacher' where id = $1", actor.id)
            with pytest.raises(TransitionError) as exc:
                await reg.bootstrap_baseline(s, actor=actor, installed_digest=H64)
            assert exc.value.code == "admin_required"
        assert (await auth_row(db, aid))["consumed_at"] is None and (await q("SUPER", db, "select count(*) from ai_model_versions"))[0][0] == 0
    finally:
        await engine.dispose()


async def test_e1_database_level_actor_rules_hold_even_if_the_service_were_bypassed(clone):
    """The consume trigger itself demands an active Admin as actor == registered_by (the application role is the only caller; it can still not forge an inactive/non-admin actor)."""
    db = clone
    await authorize(db)
    engine, S = app_session(db)
    try:
        async with S() as s:
            admin = await make_user(s, UserRole.ADMIN)
            student = await make_user(s, UserRole.STUDENT)
            k, ref = key_and_ref()
            async def attempt(actor_setting, registered_by):
                async with engine.begin() as c:
                    if actor_setting is not None:
                        await c.execute(text("select set_config('app.actor_id', :a, true)"), {"a": actor_setting})
                    mid = uuid.uuid4()
                    await c.execute(text("insert into ai_models (id,key,display_name,provider,model_type) values (:i,:k,:k,'ollama','base')"), {"i": mid, "k": k})
                    await c.execute(text("insert into ai_model_versions (id,model_id,version_label,provider,origin,artifact_ref,artifact_digest,config,config_sha256,status,evaluation_status,bootstrap,is_baseline,fingerprint,registered_by) "
                                         "values (gen_random_uuid(),:m,'baseline','ollama','external_pull',:r,:d,'{}'::jsonb,:h,'active','not_evaluated',true,true,:f,:u)"),
                                    {"m": mid, "r": ref, "d": H64, "h": "d" * 64, "f": "f" * 64, "u": registered_by})
            for setting, reg_by, needle in [(None, admin.id, "needs the authenticated Admin id"), ("not-a-uuid", admin.id, "needs the authenticated Admin id"),
                                            (str(student.id), student.id, "not an active Admin"), (str(admin.id), student.id, "must be the registering user"),
                                            (str(uuid.uuid4()), None, "must be the registering user")]:
                with pytest.raises(Exception) as exc:
                    await attempt(setting, reg_by)
                assert needle in str(exc.value), (setting, str(exc.value)[:200])
        assert (await q("SUPER", db, "select count(*) from ai_model_versions"))[0][0] == 0
        assert (await q("SUPER", db, "select count(*) from ai_bootstrap_authorizations where consumed_at is not null"))[0][0] == 0
    finally:
        await engine.dispose()


async def test_e1_concurrent_bootstrap_requests_exactly_one_wins(clone):
    db = clone
    aid = await authorize(db)
    engine, S = app_session(db)
    try:
        async with S() as s0:
            admin = await make_user(s0, UserRole.ADMIN)

        async def one():
            async with S() as s:
                try:
                    v = await reg.bootstrap_baseline(s, actor=admin, installed_digest=H64)
                    return ("ok", v.id)
                except TransitionError as e:
                    return ("refused", e.code)
                except Exception as e:  # a unique-index loser may surface as a database error: still a refusal
                    return ("db_error", type(e).__name__)
        results = await asyncio.gather(*[one() for _ in range(6)])
        wins = [r for r in results if r[0] == "ok"]
        assert len(wins) == 1, results
        assert all(r[0] in ("refused", "db_error") for r in results if r[0] != "ok")
        row = await auth_row(db, aid)
        assert row["consumed_version_id"] == wins[0][1] and (await q("SUPER", db, "select count(*) from ai_model_versions where bootstrap"))[0][0] == 1
    finally:
        await engine.dispose()


async def test_e1_authenticated_actor_comes_from_the_principal_not_the_request(clone):
    """Static + behavioural: the endpoint takes NO body or query parameter naming an actor; the service takes the User object that get_current_user produced."""
    import inspect

    from app.api.v1 import admin_registry

    sig = inspect.signature(admin_registry.bootstrap_baseline)
    assert set(sig.parameters) == {"admin", "db"}, "no client-supplied field can influence the actor"
    src = inspect.getsource(reg.bootstrap_baseline)
    assert "app.actor_id" in src and "actor.id" in src
    assert [p for p in inspect.signature(reg.bootstrap_baseline).parameters] == ["db", "actor", "installed_digest"], "the only inputs are the session, the authenticated principal and the digest read from Ollama"


# ================================================================================================================= B4 baseline freeze
async def _bootstrapped(db):
    await authorize(db)
    engine, S = app_session(db)
    async with S() as s:
        admin = await make_user(s, UserRole.ADMIN)
        v = await reg.bootstrap_baseline(s, actor=admin, installed_digest=H64)
    return engine, v, admin


async def test_b4_the_baseline_can_never_be_relabelled_evaluated(clone):
    db = clone
    engine, v, admin = await _bootstrapped(db)
    try:
        for stmt in ("update ai_model_versions set evaluation_status = 'passed' where id = $1",
                     "update ai_model_versions set evaluation_status = 'in_progress' where id = $1",
                     "update ai_model_versions set passed_run_id = gen_random_uuid() where id = $1",
                     "update ai_model_versions set training_run_ref = gen_random_uuid() where id = $1",
                     "update ai_model_versions set dataset_version_ref = gen_random_uuid() where id = $1",
                     "update ai_model_versions set is_baseline = false where id = $1",
                     "update ai_model_versions set origin = 'training_output' where id = $1",
                     "update ai_model_versions set status = 'evaluation_passed' where id = $1",
                     "update ai_model_versions set bootstrap = false where id = $1"):
            msg = await refused("APP", db, stmt, v.id)
            assert "bootstrap" in msg.lower() or "immutable" in msg.lower() or "evaluat" in msg.lower(), (stmt, msg)
        row = (await q("SUPER", db, "select status::text, evaluation_status::text, passed_run_id, is_baseline, bootstrap from ai_model_versions where id=$1", v.id))[0]
        assert tuple(row) == ("active", "not_evaluated", None, True, True)
        # ordinary, non-evidence updates still work for the application role
        await x("APP", db, "update ai_model_versions set notes = 'ordinary update' where id = $1", v.id)
        # a legitimate retirement (active -> disabled) is not blocked by the freeze
        await x("APP", db, "update ai_model_versions set status = 'disabled', disabled_at = now(), disabled_reason = 'rotate' where id = $1", v.id)
    finally:
        await engine.dispose()


async def test_b4b_documented_bypass_limits_superuser_and_owner_but_not_tl_app(clone):
    """Evidence for the report: who CAN bypass the freeze. The application role cannot; a superuser (session_replication_role) and an owner-level identity
    (DISABLE TRIGGER) can -- that is why migrator/break-glass credentials must never reach a runtime container."""
    db = clone
    engine, v, admin = await _bootstrapped(db)
    try:
        await denied("APP", db, "set session_replication_role = replica")
        await denied("APP", db, "alter table ai_model_versions disable trigger ai_model_versions_bootstrap_row_freeze")
        c = await asyncpg.connect(dsn("SUPER", db))
        try:
            await c.execute("set session_replication_role = replica")
            await c.execute("update ai_model_versions set evaluation_status = 'passed' where id = $1", v.id)  # superuser bypass works: documented limit
        finally:
            await c.close()
        c = await asyncpg.connect(dsn("MIG", db))
        try:
            assert (await c.fetchval("select current_user")) == "tl_owner"
            async with c.transaction():
                await c.execute("alter table ai_model_versions disable trigger ai_model_versions_bootstrap_row_freeze")  # owner-level bypass works: documented limit
                await c.execute("update ai_model_versions set evaluation_status = 'failed' where id = $1", v.id)
                await c.execute("alter table ai_model_versions enable trigger ai_model_versions_bootstrap_row_freeze")
        finally:
            await c.close()
    finally:
        await engine.dispose()


# ================================================================================================================= D: privileges behave, not just exist
async def test_d1_per_table_privileges_by_behaviour(clone):
    db = clone
    mutable = "users"
    assert "permission denied" in await denied("APP", db, "delete from users")
    assert "permission denied" in await denied("APP", db, "truncate users")
    assert "permission denied" in await denied("APP", db, "select * from alembic_version")
    assert "permission denied" in await denied("APP", db, "update alembic_version set version_num = 'x'")
    assert "permission denied" in await denied("APP", db, "insert into alembic_version (version_num) values ('x')")
    for t in ("ai_model_audit_logs", "ai_model_status_events", "ai_training_events", "training_benchmark_exclusions", "training_claim_events", "training_consents",
              "training_sample_annotations", "training_sample_reviews", "training_sample_scores"):
        await q("APP", db, f"select count(*) from {t}")  # SELECT allowed
        col = (await q("SUPER", db, "select column_name from information_schema.columns where table_schema='public' and table_name=$1 and is_identity='NO' and is_generated='NEVER' order by ordinal_position limit 1", t))[0][0]
        assert "permission denied" in await denied("APP", db, f'update {t} set "{col}" = "{col}"')  # no UPDATE privilege (append-only)
        assert "permission denied" in await denied("APP", db, f"delete from {t}")
    assert (await q("APP", db, f"select count(*) from {mutable}"))[0][0] >= 0
    # identity sequences need no privilege for INSERT (verified: tl_app has none on any sequence)
    assert (await q("SUPER", db, "select count(*) from pg_class c where relkind='S' and relnamespace='public'::regnamespace and (has_sequence_privilege('tl_app', c.oid, 'USAGE') or has_sequence_privilege('tl_app', c.oid, 'SELECT') or has_sequence_privilege('tl_app', c.oid, 'UPDATE'))"))[0][0] == 0
    await denied("APP", db, "select nextval('ai_training_events_id_seq')")
    await denied("APP", db, "select currval('ai_training_events_id_seq')")


async def test_d2_objects_created_after_the_policy_get_nothing_for_tl_app(clone):
    db = clone
    # the migrator really acts as tl_owner (per-database role default), as every migration does
    c = await asyncpg.connect(dsn("MIG", db))
    try:
        assert await c.fetchval("select current_user") == "tl_owner"
        await c.execute("create table d5m_after_policy (id int primary key, v text)")
        await c.execute("create sequence d5m_after_policy_seq")
        await c.execute("create function d5m_after_policy_fn() returns int language sql as 'select 1'")
    finally:
        await c.close()
    assert "permission denied" in await denied("APP", db, "select * from d5m_after_policy")
    assert "permission denied" in await denied("APP", db, "insert into d5m_after_policy values (1,'x')")
    assert "permission denied" in await denied("APP", db, "select nextval('d5m_after_policy_seq')")
    assert "permission denied" in await denied("APP", db, "select d5m_after_policy_fn()")
    pub = (await q("SUPER", db, "select proacl is null or exists (select 1 from aclexplode(proacl) e where e.grantee = 0) from pg_proc where proname='d5m_after_policy_fn'"))[0][0]
    assert pub is False, "new functions are not executable by PUBLIC (default privileges revoke it)"
    assert (await q("SUPER", db, "select count(*) from pg_default_acl d where exists (select 1 from aclexplode(d.defaclacl) e where e.grantee = 'tl_app'::regrole)"))[0][0] == 0
    # the new object is owned by tl_owner, not by a login role
    assert (await q("SUPER", db, "select pg_get_userbyid(relowner) from pg_class where relname='d5m_after_policy'"))[0][0] == "tl_owner"


# ================================================================================================================= superuser guard against real roles
async def test_e2_guard_against_real_database_identities(clone):
    db = clone
    app_engine = create_async_engine(dsn("APP", db).replace("postgresql://", "postgresql+asyncpg://"))
    mig_engine = create_async_engine(dsn("MIG", db).replace("postgresql://", "postgresql+asyncpg://"))
    su_engine = create_async_engine(dsn("SUPER", db).replace("postgresql://", "postgresql+asyncpg://"))
    try:
        for env, explicit in (("production", True), ("staging", True), ("uat", True), ("development", True), ("test", True), (None, False), ("", True)):
            await enforce_database_identity(app_engine, environment=env, explicit=explicit, component="api")  # tl_app starts everywhere
            await enforce_database_identity(mig_engine, environment=env, explicit=explicit, component="api")  # tl_migrator is not a superuser
        for env, explicit in (("production", True), ("staging", True), ("uat", True), ("prod", True), (None, False), ("", True), ("development", False), ("Development", True)):
            with pytest.raises(UnsafeDatabaseIdentityError) as exc:
                await enforce_database_identity(su_engine, environment=env, explicit=explicit, component="worker")
            assert "d5m_super" in str(exc.value) and "@" not in str(exc.value) and "postgresql" not in str(exc.value).replace("PostgreSQL", "")
        for env in ("development", "test"):
            await enforce_database_identity(su_engine, environment=env, explicit=True, component="worker")  # explicitly configured developer machine: accepted with a warning
    finally:
        await app_engine.dispose(); await mig_engine.dispose(); await su_engine.dispose()


# ================================================================================================================= E1 over HTTP with REAL JWTs (authenticated principal, no overrides of get_current_user)
async def test_e1_http_real_tokens_anonymous_student_teacher_demoted_admin_then_admin_and_duplicate(clone, monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.api.v1 import admin_registry
    from app.core.security import create_access_token
    from app.db.session import get_db

    db = clone
    aid = await authorize(db)
    engine, S = app_session(db)
    try:
        async def _db():
            async with S() as s:
                yield s

        async def _digest(_tag):
            return H64

        monkeypatch.setattr(admin_registry.reg, "fetch_ollama_digest", _digest)
        app = FastAPI()
        app.include_router(admin_registry.router, prefix="/api/v1")
        app.dependency_overrides[get_db] = _db  # only the session factory is replaced (still tl_app on the scratch clone); authentication is the REAL dependency
        url = "/api/v1/admin/ai/registry/baseline/bootstrap"
        async with S() as s:
            admin = await make_user(s, UserRole.ADMIN)
            student = await make_user(s, UserRole.STUDENT)
            teacher = await make_user(s, UserRole.TEACHER)
            tok = {u.role.value: {"Authorization": "Bearer " + create_access_token(str(u.id), u.role.value)} for u in (admin, student, teacher)}
            admin_id = admin.id
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            assert (await c.post(url)).status_code == 401, "anonymous"
            assert (await c.post(url, headers={"Authorization": "Bearer not-a-token"})).status_code == 401, "garbage token"
            assert (await c.post(url, headers=tok["student"])).status_code == 403
            assert (await c.post(url, headers=tok["teacher"])).status_code == 403
            # a body that names another actor is ignored: the endpoint declares no body, the actor is the token's principal
            await x("SUPER", db, "update users set role = 'teacher' where id = $1", admin_id)
            demoted = await c.post(url, headers=tok["admin"], json={"actor": str(admin_id), "actor_id": str(admin_id)})
            assert demoted.status_code == 403, "an admin demoted after the token was issued is refused (role is read from the database on every request)"
            assert (await auth_row(db, aid))["consumed_at"] is None
            await x("SUPER", db, "update users set role = 'admin' where id = $1", admin_id)
            ok = await c.post(url, headers=tok["admin"], json={"actor": str(uuid.uuid4())})
            assert ok.status_code == 201, ok.text
            assert ok.json()["evaluationStatus"] == "not_evaluated"
            dup = await c.post(url, headers=tok["admin"])
            assert dup.status_code == 409 and dup.json()["detail"]["code"] == "already_bootstrapped"
        row = await auth_row(db, aid)
        assert row["consumed_actor"] == admin_id, "recorded actor = the authenticated principal, not the body"
    finally:
        await engine.dispose()
