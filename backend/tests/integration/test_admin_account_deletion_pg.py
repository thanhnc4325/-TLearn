"""Admin account deletion (owner decisions D1-D6, migration g5d0b2c4e6f8) against a REAL disposable PostgreSQL database.

* The application runs as the least-privilege runtime role `tl_app` (DATABASE_URL), exactly like DEV, through the real FastAPI app over ASGI.
* Synthetic fixtures are written through a SEPARATE superuser connection (ACCTDEL_FIXTURE_DSN) on the same disposable database.
* Every test first re-verifies the target: database name ^scratch_acctdel_..., host tlearn-day5m-scratch-pg, cluster system identifier is NOT DEV's,
  the database carries the disposable-test marker comment, and every account in it is a SYNTHETIC fixture. Any mismatch fails the test before it
  touches anything. SKIPPED unless TLEARN_SCRATCH_DB_TEST=1.
* Fixture rows in tables whose INSERT guard needs the full D9/AI machinery (capture_proofs, speaking_evaluation_runs) are inserted with
  session_replication_role=replica by the FIXTURE superuser connection only. The deletion path never does this; test_triggers_still_enabled checks
  that every append-only trigger stays enabled.

Run: tools/admin_account_deletion/run_tests.sh <scratch_acctdel_db> <evidence dir>
"""
import asyncio
import hashlib
import json
import os
import re
import uuid
from urllib.parse import urlparse

import asyncpg
import httpx
import pytest

from app.core.config import get_settings
from app.core.security import create_access_token
from app.main import app

pytestmark = pytest.mark.skipif(os.environ.get("TLEARN_SCRATCH_DB_TEST") != "1", reason="disposable scratch DB test (TLEARN_SCRATCH_DB_TEST=1)")

DEV_SYSTEM_IDENTIFIER = 7687440991502725158
MARKER = "TLEARN DISPOSABLE TEST DATABASE - admin account deletion"
SCRATCH_HOST = "tlearn-day5m-scratch-pg"
API = "/api/v1/admin"
PRIMARY_ADMIN = "admin@tlearn.edu.vn"
# owner policy 2026-12-07 (migration h6e1c3d5f7a9): exactly 4 protected accounts; the 9 former entries are revoked (append-only history kept)
PROTECTED = ("admin@tlearn.edu.vn", "student@tlearn.edu.vn", "teacher@tlearn.com", "thanh@tlearn.com")
REVOKED = (
    "r16.student@example.com", "r16.student2@example.com", "r16.teacher@example.com", "r16.teacher2@example.com", "r16.admin@example.com",
    "m41.teacher@example.com", "m41.student@example.com", "alex.nguyen@tlearn.edu.vn", "dr.sarah.jenkins@tlearn.edu.vn",
)
CASE_VARIANTS = ("ADMIN@TLearn.edu.vn", " teacher@tlearn.com", "Thanh@TLearn.com", " student@tlearn.edu.vn")
APPEND_ONLY_TRIGGERS = ("trg_user_consents_append_only", "trg_capture_proofs_append_only", "trg_admin_account_deletion_events_append_only",
                        "trg_account_deletion_protections_append_only", "trg_auth_security_events_append_only", "trg_sg_ack_append_only",
                        "trg_account_deletion_protection_revocations_append_only")


def _plain_dsn(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _app_dsn() -> str:
    return _plain_dsn(get_settings().database_url)


async def _verify_target(conn: asyncpg.Connection) -> dict:
    """STOP conditions of the directive (section 5): proven disposable, not DEV/Staging/Production, synthetic data only."""
    fx_url, app_url = urlparse(os.environ["ACCTDEL_FIXTURE_DSN"]), urlparse(_app_dsn())
    assert fx_url.hostname == app_url.hostname == SCRATCH_HOST, "not the isolated scratch cluster"
    assert fx_url.path == app_url.path, "fixture and app connections point at different databases"
    assert app_url.username == "tl_app", "the application must run as tl_app"
    row = await conn.fetchrow(
        "SELECT current_database() AS db, (SELECT system_identifier FROM pg_control_system()) AS sysid,"
        " shobj_description((SELECT oid FROM pg_database WHERE datname = current_database()), 'pg_database') AS marker,"
        " (SELECT count(*) FROM public.users WHERE full_name NOT LIKE 'SYNTHETIC %') AS non_synthetic")
    assert re.fullmatch(r"scratch_acctdel_[a-z0-9_]+", row["db"]), row["db"]
    assert row["sysid"] != DEV_SYSTEM_IDENTIFIER, "cluster identity is DEV"
    assert row["marker"] == MARKER, "database is not marked disposable"
    assert row["non_synthetic"] == 0, "non-synthetic account present"
    return dict(row)


@pytest.fixture
async def fx():
    conn = await asyncpg.connect(os.environ["ACCTDEL_FIXTURE_DSN"])
    try:
        await _verify_target(conn)
        yield conn
    finally:
        await conn.close()


@pytest.fixture(autouse=True)
async def _fresh_engine_and_flag(monkeypatch):
    from app.db import session as app_session
    await app_session.engine.dispose(close=False)
    monkeypatch.setattr(get_settings(), "admin_account_deletion_enabled", True)
    yield
    await app_session.engine.dispose()


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=60)


def _auth(uid: uuid.UUID, role: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(str(uid), role)}"}


async def mk_user(fx, role: str, *, email: str | None = None, active: bool = True) -> tuple[uuid.UUID, str]:
    uid = uuid.uuid4()
    email = email or f"acctdel-{role}-{uid.hex[:10]}@acctdel-test.example"
    await fx.execute(
        "INSERT INTO public.users (id, email, hashed_password, full_name, role, is_active, account_status)"
        " VALUES ($1, $2, 'synthetic-not-a-password-hash', $3, $4::user_role, $5, 'active')",
        uid, email, f"SYNTHETIC {role}", role, active)
    return uid, email


async def mk_course(fx, teacher: uuid.UUID, *, lesson: bool = False) -> tuple[uuid.UUID, uuid.UUID | None]:
    cid = uuid.uuid4()
    await fx.execute("INSERT INTO public.courses (id, title, description, level, teacher_id, duration_hours, rating)"
                     " VALUES ($1, 'SYNTHETIC course', 'synthetic', 'beginner', $2, 1, 0)", cid, teacher)
    lid = None
    if lesson:
        lid = uuid.uuid4()
        await fx.execute("INSERT INTO public.lessons (id, course_id, title, order_index, description, duration_minutes)"
                         " VALUES ($1, $2, 'SYNTHETIC lesson', 1, 'synthetic', 10)", lid, cid)
    return cid, lid


async def mk_page(fx, lesson: uuid.UUID) -> uuid.UUID:
    deck, page = uuid.uuid4(), uuid.uuid4()
    await fx.execute("INSERT INTO public.slide_decks (id, lesson_id, original_file_path, file_type, status)"
                     " SELECT $1, $2, '/nonexistent/synthetic.pdf', e.enumlabel::slide_file_type, s.enumlabel::slide_deck_status"
                     " FROM pg_enum e, pg_enum s WHERE e.enumtypid = 'slide_file_type'::regtype AND s.enumtypid = 'slide_deck_status'::regtype LIMIT 1",
                     deck, lesson)
    await fx.execute("INSERT INTO public.slide_pages (id, slide_deck_id, page_number, title, extracted_text) VALUES ($1, $2, 1, 'p', 'synthetic')", page, deck)
    return page


async def mk_chat(fx, user: uuid.UUID, lesson: uuid.UUID, messages: int = 2) -> tuple[uuid.UUID, list[uuid.UUID]]:
    sid = uuid.uuid4()
    await fx.execute("INSERT INTO public.chat_sessions (id, user_id, lesson_id, title) VALUES ($1, $2, $3, 'SYNTHETIC chat')", sid, user, lesson)
    mids = []
    for i in range(messages):
        mid = uuid.uuid4()
        await fx.execute("INSERT INTO public.chat_messages (id, session_id, role, content) VALUES ($1, $2, $3::chat_role, 'synthetic')",
                         mid, sid, "user" if i % 2 == 0 else "assistant")
        mids.append(mid)
    return sid, mids


async def snapshot(fx) -> dict[str, int]:
    tables = [r["relname"] for r in await fx.fetch(
        "SELECT c.relname FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p')"
        " AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid='pg_class'::regclass AND d.objid=c.oid AND d.deptype='e') ORDER BY 1")]
    sql = " UNION ALL ".join(f"SELECT '{t}' AS t, count(*) AS n FROM public.\"{t}\"" for t in tables)
    return {r["t"]: r["n"] for r in await fx.fetch(sql)}


def delta(before: dict, after: dict) -> dict[str, int]:
    return {t: after.get(t, 0) - before.get(t, 0) for t in set(before) | set(after) if after.get(t, 0) != before.get(t, 0)}


async def preview(c, admin, target):
    return await c.post(f"{API}/users/{target}/deletion-check", headers=_auth(admin, "admin"))


async def delete(c, admin, target, email, op=None):
    return await c.request("DELETE", f"{API}/users/{target}", headers=_auth(admin, "admin"),
                           json={"confirmEmail": email, "operationId": str(op or uuid.uuid4())})


async def audit_rows(fx, target):
    return [dict(r) for r in await fx.fetch("SELECT * FROM public.admin_account_deletion_events WHERE target_user_id = $1 ORDER BY created_at", target)]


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


# ===================================================================================== target identity
async def test_target_is_disposable_scratch_database(fx):
    info = await _verify_target(fx)
    print("TARGET", info)
    _assert_migrated_to_the_code_head_through(await fx.fetchval("SELECT version_num FROM alembic_version"), "i7f2d4e6a8b0")


# ===================================================================================== feature flag
async def test_feature_flag_off_disables_everything(fx, monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_account_deletion_enabled", False)
    admin, _ = await mk_user(fx, "admin")
    target, email = await mk_user(fx, "student")
    async with _client() as c:
        st = await c.get(f"{API}/account-deletion/status", headers=_auth(admin, "admin"))
        p = await preview(c, admin, target)
        d = await delete(c, admin, target, email)
    assert st.status_code == 200 and st.json() == {"enabled": False}
    assert p.status_code == d.status_code == 404
    assert p.json()["message"]["code"] == d.json()["message"]["code"] == "feature_disabled"
    assert await fx.fetchval("SELECT count(*) FROM public.users WHERE id = $1", target) == 1


# ===================================================================================== authorization
async def test_authorization(fx):
    admin, _ = await mk_user(fx, "admin")
    inactive_admin, _ = await mk_user(fx, "admin", active=False)
    student, _ = await mk_user(fx, "student")
    teacher, _ = await mk_user(fx, "teacher")
    target, email = await mk_user(fx, "student")
    async with _client() as c:
        anon_p = await c.post(f"{API}/users/{target}/deletion-check")
        anon_d = await c.request("DELETE", f"{API}/users/{target}", json={"confirmEmail": email, "operationId": str(uuid.uuid4())})
        anon_s = await c.get(f"{API}/account-deletion/status")
        res = {}
        for name, uid, role in (("student", student, "student"), ("teacher", teacher, "teacher"), ("inactive_admin", inactive_admin, "admin")):
            res[name] = ((await c.post(f"{API}/users/{target}/deletion-check", headers=_auth(uid, role))).status_code,
                         (await c.request("DELETE", f"{API}/users/{target}", headers=_auth(uid, role),
                                          json={"confirmEmail": email, "operationId": str(uuid.uuid4())})).status_code)
        ok = await preview(c, admin, target)
    assert anon_p.status_code == anon_d.status_code == anon_s.status_code == 401
    assert res["student"] == (403, 403) and res["teacher"] == (403, 403)
    assert res["inactive_admin"] == (401, 401)
    assert ok.status_code == 200 and ok.json()["status"] == "eligible"
    assert await fx.fetchval("SELECT count(*) FROM public.users WHERE id = $1", target) == 1


async def test_database_enforces_admin_actor_independently(fx):
    """Called directly as tl_app (bypassing the API): a non-admin or inactive-admin actor is refused by the function itself."""
    student, _ = await mk_user(fx, "student")
    inactive_admin, _ = await mk_user(fx, "admin", active=False)
    target, email = await mk_user(fx, "student")
    app_conn = await asyncpg.connect(_app_dsn())
    try:
        for actor in (student, inactive_admin, uuid.uuid4()):
            with pytest.raises(asyncpg.RaiseError, match="ACCOUNT_DELETION_ACTOR_NOT_ADMIN"):
                await app_conn.fetchval("SELECT public.admin_delete_user_account($1, $2, $3, $4)", actor, target, email, uuid.uuid4())
            with pytest.raises(asyncpg.RaiseError, match="ACCOUNT_DELETION_ACTOR_NOT_ADMIN"):
                await app_conn.fetchval("SELECT public.admin_account_deletion_check($1, $2)", actor, target)
    finally:
        await app_conn.close()
    assert await fx.fetchval("SELECT count(*) FROM public.users WHERE id = $1", target) == 1


async def _user_by_email(fx, email: str, role: str) -> uuid.UUID:
    uid = await fx.fetchval("SELECT id FROM public.users WHERE email = $1", email)
    if uid is None:
        uid, _ = await mk_user(fx, role, email=email)
    return uid


async def _case_variants_cannot_exist(fx) -> None:
    """i7f2d4e6a8b0: a case / whitespace look-alike of a kept account can no longer be created next to it (the functions would refuse it
    as protected too, but it could then never be removed); the database refuses it, even for the superuser."""
    for variant in CASE_VARIANTS:
        with pytest.raises(asyncpg.RaiseError, match="KEPT_ACCOUNT_EMAIL_RESERVED"):
            await mk_user(fx, _role_for(variant), email=variant)


def _role_for(email: str) -> str:
    e = email.strip().lower()
    return "admin" if e.startswith("admin@") else "teacher" if e.startswith("teacher@") else "student"


async def test_self_is_refused_and_another_admin_is_deletable(fx):
    """Owner policy 2026-12-07: an Admin can never delete itself; another (non-Primary) Admin with no blocking data CAN be deleted."""
    admin, admin_email = await mk_user(fx, "admin")
    other_admin, other_email = await mk_user(fx, "admin")
    async with _client() as c:
        p_self = await preview(c, admin, admin)
        d_self = await delete(c, admin, admin, admin_email)
        p_adm = await preview(c, admin, other_admin)
        d_adm = await delete(c, admin, other_admin, other_email)
    assert p_self.json()["status"] == "blocked" and p_self.json()["reasonCode"] == "SELF_DELETE"
    assert d_self.status_code == 409 and d_self.json()["message"]["code"] == "SELF_DELETE"
    assert p_adm.status_code == 200 and p_adm.json()["status"] == "eligible", p_adm.text
    assert d_adm.status_code == 200 and d_adm.json()["status"] == "deleted", d_adm.text
    assert await fx.fetchval("SELECT count(*) FROM public.users WHERE id = $1", admin) == 1
    assert await fx.fetchval("SELECT count(*) FROM public.users WHERE id = $1", other_admin) == 0
    # the API-layer self refusal is audited (ids + reason only)
    rows = await audit_rows(fx, admin)
    assert [(r["outcome"], r["reason_code"], r["actor_user_id"]) for r in rows] == [("rejected", "SELF_DELETE", admin)]


async def test_last_active_admin_is_never_deletable(fx):
    """Inside a rolled-back transaction every other Admin is made inactive: the assessment then refuses the remaining one."""
    admin, _ = await mk_user(fx, "admin")
    tr = fx.transaction()
    await tr.start()
    try:
        # i7f2d4e6a8b0: the Primary Admin can never be deactivated (database trigger), so it is left as is here
        await fx.execute("UPDATE public.users SET is_active = false WHERE role = 'admin' AND id <> $1 AND lower(btrim(email)) <> $2", admin, PRIMARY_ADMIN)
        primary_active = await fx.fetchval("SELECT count(*) FROM public.users WHERE lower(btrim(email)) = $1 AND is_active", PRIMARY_ADMIN)
        res = json.loads(await fx.fetchval("SELECT public.account_deletion_assess($1)", admin))
        if primary_active:        # the active Primary Admin always remains: another Admin is never the last one
            assert res["reason_code"] != "LAST_ACTIVE_ADMIN", res
        else:
            assert (res["status"], res["reason_code"]) == ("blocked", "LAST_ACTIVE_ADMIN")
    finally:
        await tr.rollback()
    assert await fx.fetchval("SELECT count(*) FROM public.users WHERE id = $1", admin) == 1


# ===================================================================================== protected identities
async def test_the_4_protected_identities_and_case_variants(fx):
    admin, _ = await mk_user(fx, "admin")
    seeded = {r["email_normalized"] for r in await fx.fetch("SELECT email_normalized FROM public.account_deletion_protections")}
    revoked = {r["email_normalized"] for r in await fx.fetch("SELECT email_normalized FROM public.account_deletion_protection_revocations")}
    assert seeded - revoked == set(PROTECTED) and revoked == set(REVOKED) and len(seeded) == 13
    targets = [(await _user_by_email(fx, e, _role_for(e)), e) for e in PROTECTED]
    await _case_variants_cannot_exist(fx)
    before = await snapshot(fx)
    results = []
    async with _client() as c:
        for uid, email in targets:
            p = await preview(c, admin, uid)
            d = await delete(c, admin, uid, email)
            results.append((email, p.json().get("status"), p.json().get("reasonCode"), d.status_code, d.json()["message"]["code"]))
    for email, st, reason, code, dcode in results:
        want = "PRIMARY_ADMIN" if email.strip().lower() == PRIMARY_ADMIN else "PROTECTED"
        assert (st, reason, code, dcode) == ("protected", want, 409, want), email
    # nothing is deleted; each refused DELETE request leaves exactly one audit row (the preview writes nothing)
    assert delta(before, await snapshot(fx)) == {"admin_account_deletion_events": len(targets)}
    for uid, email in targets:
        rows = await audit_rows(fx, uid)
        want = "PRIMARY_ADMIN" if email.strip().lower() == PRIMARY_ADMIN else "PROTECTED"
        assert [(r["outcome"], r["reason_code"]) for r in rows][-1:] == [("protected", want)], email
    assert await fx.fetchval("SELECT count(*) FROM public.users WHERE id = ANY($1::uuid[])", [u for u, _ in targets]) == len(targets)
    # the list marks exactly the protected identities, and the Primary Admin (display hints for hiding Xóa / Khóa)
    plain, plain_email = await mk_user(fx, "student")
    async with _client() as c:
        for uid, email in targets + [(plain, plain_email)]:
            r = await c.get(f"{API}/users", params={"page_size": 100, "search": email.strip().split("@")[0]}, headers=_auth(admin, "admin"))
            assert r.status_code == 200, r.text
            item = next(u for u in r.json()["items"] if u["id"] == str(uid))   # by id: the API returns EmailStr-normalized addresses
            assert item["deletionProtected"] is (uid != plain), email
            assert item["primaryAdmin"] is (email.strip().lower() == PRIMARY_ADMIN), email


async def test_primary_admin_refused_whoever_asks_and_cannot_be_locked(fx):
    primary = await _user_by_email(fx, PRIMARY_ADMIN, "admin")
    other_admin, _ = await mk_user(fx, "admin")
    async with _client() as c:
        # another Admin cannot delete it
        d = await delete(c, other_admin, primary, PRIMARY_ADMIN)
        # the Primary Admin itself is told it is the Primary Admin (refused either way)
        d_self = await delete(c, primary, primary, PRIMARY_ADMIN)
        # Khóa / Hạn chế lại / role change are refused by the service, whatever the UI shows
        lock = await c.patch(f"{API}/users/{primary}", json={"isActive": False}, headers=_auth(other_admin, "admin"))
        demote = await c.patch(f"{API}/users/{primary}", json={"role": "teacher"}, headers=_auth(other_admin, "admin"))
        restrict = await c.patch(f"{API}/users/{primary}", json={"accountStatus": "pending_activation"}, headers=_auth(other_admin, "admin"))
        # Student / Teacher are refused before anything else
        stu, _ = await mk_user(fx, "student")
        tea, _ = await mk_user(fx, "teacher")
        d_stu = await c.request("DELETE", f"{API}/users/{primary}", headers=_auth(stu, "student"),
                                json={"confirmEmail": PRIMARY_ADMIN, "operationId": str(uuid.uuid4())})
        d_tea = await c.request("DELETE", f"{API}/users/{primary}", headers=_auth(tea, "teacher"),
                                json={"confirmEmail": PRIMARY_ADMIN, "operationId": str(uuid.uuid4())})
    assert d.status_code == 409 and d.json()["message"]["code"] == "PRIMARY_ADMIN"
    assert d_self.status_code == 409 and d_self.json()["message"]["code"] == "PRIMARY_ADMIN"
    assert (lock.status_code, demote.status_code, restrict.status_code) == (400, 400, 400), (lock.text, demote.text, restrict.text)
    assert d_stu.status_code == 403 and d_tea.status_code == 403
    row = await fx.fetchrow("SELECT role::text AS role, is_active, account_status::text AS st FROM public.users WHERE id = $1", primary)
    assert dict(row) == {"role": "admin", "is_active": True, "st": "active"}


async def test_former_protected_identities_are_no_longer_protected(fx):
    """The 9 revoked identities follow the normal D3 rules: with no blocking data they are eligible (preview only, nothing deleted here)."""
    admin, _ = await mk_user(fx, "admin")
    async with _client() as c:
        for email in REVOKED:
            if await fx.fetchval("SELECT count(*) FROM public.retired_login_emails WHERE email_sha256 = sha256(convert_to($1, 'UTF8'))", email):
                with pytest.raises(asyncpg.RaiseError, match="LOGIN_EMAIL_RETIRED"):   # removed earlier on this database: can never come back
                    await mk_user(fx, "student", email=email)
                continue
            uid = await _user_by_email(fx, email, "student")
            p = await preview(c, admin, uid)
            assert p.status_code == 200 and p.json()["status"] in {"eligible", "blocked"} and p.json()["reasonCode"] not in {"PROTECTED", "PRIMARY_ADMIN"}, email


async def test_database_refuses_protected_primary_and_self_independently(fx):
    """Called directly as tl_app (bypassing the API layer): the database function alone refuses every protected identity (any case),
    the Primary Admin (whatever its role) and the actor's own account, and audits each refusal."""
    admin, admin_email = await mk_user(fx, "admin")
    other_admin, other_email = await mk_user(fx, "admin")
    targets = [(await _user_by_email(fx, e, _role_for(e)), e) for e in PROTECTED]
    await _case_variants_cannot_exist(fx)
    app_conn = await asyncpg.connect(_app_dsn())
    try:
        for uid, email in targets:
            chk = json.loads(await app_conn.fetchval("SELECT public.admin_account_deletion_check($1, $2)", admin, uid))
            res = json.loads(await app_conn.fetchval("SELECT public.admin_delete_user_account($1, $2, $3, $4)", admin, uid, email, uuid.uuid4()))
            expected = ("protected", "PRIMARY_ADMIN") if email.strip().lower() == PRIMARY_ADMIN else ("protected", "PROTECTED")
            assert (chk["status"], chk["reason_code"]) == expected, email
            assert (res["status"], res["reason_code"]) == expected, email
        res = json.loads(await app_conn.fetchval("SELECT public.admin_delete_user_account($1, $2, $3, $4)", admin, admin, admin_email, uuid.uuid4()))
        assert (res["status"], res["reason_code"]) == ("rejected", "SELF_DELETE")
        # a non-Primary Admin is no longer refused for its role alone: a wrong e-mail is the only reason here
        res = json.loads(await app_conn.fetchval("SELECT public.admin_delete_user_account($1, $2, $3, $4)", admin, other_admin, "x@example.com", uuid.uuid4()))
        assert (res["status"], res["reason_code"]) == ("rejected", "EMAIL_MISMATCH")
    finally:
        await app_conn.close()
    ids = [u for u, _ in targets] + [admin, other_admin]
    assert await fx.fetchval("SELECT count(*) FROM public.users WHERE id = ANY($1::uuid[])", ids) == len(set(ids))
    assert await fx.fetchval("SELECT count(*) FROM public.admin_account_deletion_events WHERE actor_user_id = $1 AND outcome <> 'deleted'", admin) == len(targets) + 2


async def test_record_refusal_only_records_true_reasons(fx):
    """admin_account_deletion_record_refusal: audit-only; re-validates the actor and that the reason is true; idempotent; never deletes."""
    admin, _ = await mk_user(fx, "admin")
    student, _ = await mk_user(fx, "student")
    plain, _ = await mk_user(fx, "student")
    primary = await _user_by_email(fx, PRIMARY_ADMIN, "admin")
    kept = await _user_by_email(fx, "thanh@tlearn.com", "student")
    before = await snapshot(fx)
    app_conn = await asyncpg.connect(_app_dsn())
    try:
        call = "SELECT public.admin_account_deletion_record_refusal($1, $2, $3, $4)"
        op = uuid.uuid4()
        r1 = json.loads(await app_conn.fetchval(call, admin, primary, "PRIMARY_ADMIN", op))
        r2 = json.loads(await app_conn.fetchval(call, admin, primary, "PRIMARY_ADMIN", op))
        assert (r1["status"], r1["reason_code"], r1["replayed"]) == ("protected", "PRIMARY_ADMIN", False)
        assert r2["replayed"] is True
        r3 = json.loads(await app_conn.fetchval(call, admin, kept, "PROTECTED", uuid.uuid4()))
        r4 = json.loads(await app_conn.fetchval(call, admin, admin, "SELF_DELETE", uuid.uuid4()))
        assert (r3["status"], r4["status"]) == ("protected", "rejected")
        for actor, target, reason, err in (
            (admin, plain, "PROTECTED", "ACCOUNT_DELETION_REFUSAL_MISMATCH"),        # a false reason is never recorded
            (admin, kept, "PRIMARY_ADMIN", "ACCOUNT_DELETION_REFUSAL_MISMATCH"),
            (admin, plain, "SELF_DELETE", "ACCOUNT_DELETION_REFUSAL_MISMATCH"),
            (student, primary, "PRIMARY_ADMIN", "ACCOUNT_DELETION_ACTOR_NOT_ADMIN"),
            (admin, primary, "DELETED", "ACCOUNT_DELETION_INVALID_ARGUMENT"),
        ):
            with pytest.raises(asyncpg.PostgresError, match=err):
                await app_conn.fetchval(call, actor, target, reason, uuid.uuid4())
        with pytest.raises(asyncpg.RaiseError, match="ACCOUNT_DELETION_OPERATION_REUSED"):
            await app_conn.fetchval(call, admin, kept, "PROTECTED", op)
    finally:
        await app_conn.close()
    assert delta(before, await snapshot(fx)) == {"admin_account_deletion_events": 3}


# ===================================================================================== blockers
async def _blocker(fx, kind: str, target: uuid.UUID, other: uuid.UUID, teacher: uuid.UUID) -> None:
    course, lesson = await mk_course(fx, teacher, lesson=True)
    if kind == "consent":
        await fx.execute("INSERT INTO public.user_consents (user_id, consent_type, status, document_version, document_sha256, source)"
                         " VALUES ($1, 'service_processing', 'granted', 'v-synthetic', repeat('a', 64), 'register')", target)
    elif kind == "audit":
        await fx.execute("INSERT INTO public.auth_security_events (id, user_id, event) VALUES ($1, $2, 'password_reset_requested')", uuid.uuid4(), target)
    elif kind == "audit_no_fk":
        await fx.execute("INSERT INTO public.ai_model_audit_logs (entity_type, entity_id, action, actor_user_id) VALUES ('binding', 'synthetic', 'synthetic', $1)", target)
    elif kind in ("speaking_session", "speaking_turn"):
        sid = uuid.uuid4()
        await fx.execute("INSERT INTO public.speaking_sessions (id, user_id, topic, level, scenario, current_stage_index, status, started_at)"
                         " VALUES ($1, $2, 'synthetic', 'beginner', '{}'::jsonb, 0, 'active', now())", sid, target)
        if kind == "speaking_turn":
            await fx.execute("INSERT INTO public.speaking_session_turns (id, session_id, turn_index, role, status, audio_file_path)"
                             " VALUES ($1, $2, 0, 'user', 'completed', '/nonexistent/synthetic-turn.wav')", uuid.uuid4(), sid)
    elif kind in ("speaking_submission", "speaking_evaluation"):
        sub = uuid.uuid4()
        await fx.execute("INSERT INTO public.speaking_submissions (id, user_id, topic, audio_file_path, status, submitted_at)"
                         " VALUES ($1, $2, 'synthetic', '/nonexistent/synthetic.wav', 'completed', now())", sub, target)
        if kind == "speaking_evaluation":
            async with fx.transaction():
                await fx.execute("SET LOCAL session_replication_role = replica")
                await fx.execute("INSERT INTO public.speaking_evaluation_runs (submission_id, user_id, status) VALUES ($1, $2, 'in_progress')", sub, target)
    elif kind in ("submission_audio", "grading_result"):
        asg, sub = uuid.uuid4(), uuid.uuid4()
        await fx.execute("INSERT INTO public.assignments (id, lesson_id, type, title, instructions, max_score) VALUES ($1, $2, 'speaking', 'SYNTHETIC', 'x', 10)", asg, lesson)
        await fx.execute("INSERT INTO public.submissions (id, assignment_id, user_id, type, submitted_at, status, audio_file_path)"
                         " VALUES ($1, $2, $3, 'speaking', now(), 'pending', '/nonexistent/synthetic-sub.wav')", sub, asg, target)
        if kind == "grading_result":
            await fx.execute("INSERT INTO public.grading_results (id, submission_id, overall_score, max_score, summary_feedback, graded_at)"
                             " VALUES ($1, $2, 5, 10, 'synthetic', now())", uuid.uuid4(), sub)
    elif kind == "capture_proof":
        async with fx.transaction():
            await fx.execute("SET LOCAL session_replication_role = replica")
            await fx.execute("INSERT INTO public.capture_proofs (session_id, submission_id, user_id, verdict, chunk_count, audio_sha256, audio_ms, verifier_version, reasons)"
                             " VALUES ($1, $2, $3, 'verified', 1, $4, 1000, 'synthetic', '{}')", uuid.uuid4(), uuid.uuid4(), target,
                             hashlib.sha256(uuid.uuid4().bytes).hexdigest())   # unique: the DB refuses a replayed verified audio hash
    elif kind == "synthetic_gold":
        await fx.execute("INSERT INTO public.synthetic_gold_guide_acks (user_id, guide_version) VALUES ($1, 'synthetic')", target)
    elif kind == "ai_training":
        await fx.execute("INSERT INTO public.ai_datasets (name, task, kind, created_by) VALUES ($2, 'speaking_rubric_scoring', 'synthetic_silver', $1)", target, f"SYNTHETIC {uuid.uuid4().hex[:12]}")
    elif kind == "other_user_feedback":
        _, mids = await mk_chat(fx, target, lesson)
        await fx.execute("INSERT INTO public.message_feedback (id, message_id, user_id, rating, reported_flag) VALUES ($1, $2, $3, 'like', false)", uuid.uuid4(), mids[1], other)
    elif kind == "other_learning_data":
        await fx.execute("INSERT INTO public.learning_analytics (id, user_id, course_id, generated_at) VALUES ($1, $2, $3, now())", uuid.uuid4(), target, course)
    elif kind == "course_with_lesson":
        await mk_course(fx, target, lesson=True)
    elif kind == "course_with_other_enrollment":
        own, _ = await mk_course(fx, target)
        await fx.execute("INSERT INTO public.enrollments (id, user_id, course_id, enrolled_at, progress_percent, completed_lessons_count) VALUES ($1, $2, $3, now(), 0, 0)", uuid.uuid4(), other, own)
    else:
        raise AssertionError(kind)


BLOCKERS = {
    "consent": "CONSENT_RECORDS", "audit": "AUDIT_RECORDS", "audit_no_fk": "AUDIT_RECORDS", "speaking_session": "SPEAKING_RECORDS",
    "speaking_turn": "SPEAKING_RECORDS", "speaking_submission": "SPEAKING_RECORDS", "speaking_evaluation": "SPEAKING_RECORDS",
    "submission_audio": "SUBMISSION_RECORDS", "grading_result": "SUBMISSION_RECORDS", "capture_proof": "CAPTURE_RECORDS",
    "synthetic_gold": "SYNTHETIC_GOLD_RECORDS", "ai_training": "AI_TRAINING_RECORDS", "other_user_feedback": "OTHER_LEARNING_DATA",
    "other_learning_data": "OTHER_LEARNING_DATA", "course_with_lesson": "NON_EMPTY_COURSE", "course_with_other_enrollment": "NON_EMPTY_COURSE",
}


@pytest.mark.parametrize("kind", sorted(BLOCKERS))
async def test_each_blocker_prevents_deletion(fx, kind):
    admin, _ = await mk_user(fx, "admin")
    teacher, _ = await mk_user(fx, "teacher")
    other, _ = await mk_user(fx, "student")
    target, email = await mk_user(fx, "teacher" if kind.startswith("course_") else "student")
    await _blocker(fx, kind, target, other, teacher)
    before = await snapshot(fx)
    async with _client() as c:
        p = await preview(c, admin, target)
        d = await delete(c, admin, target, email)
    body = p.json()
    assert p.status_code == 200 and body["status"] == "blocked" and body["reasonCode"] == BLOCKERS[kind], body
    assert body["recommendation"] and "Khóa" in body["recommendation"] and body["message"].startswith("Không thể xóa")
    assert body["dependencyCounts"]["blocked"].get(BLOCKERS[kind], 0) >= 1
    assert d.status_code == 409 and d.json()["message"]["code"] == BLOCKERS[kind]
    assert delta(before, await snapshot(fx)) == {"admin_account_deletion_events": 1}   # nothing removed; one 'blocked' audit row
    rows = await audit_rows(fx, target)
    assert [(r["outcome"], r["reason_code"], r["deleted_counts"]) for r in rows] == [("blocked", BLOCKERS[kind], "{}")]


async def test_unknown_foreign_key_and_new_table_block_every_deletion(fx):
    """A table added later that references users (or a table this feature deletes from) is UNKNOWN: deletion is blocked even with zero rows."""
    admin, _ = await mk_user(fx, "admin")
    target, email = await mk_user(fx, "student")
    async with _client() as c:
        assert (await preview(c, admin, target)).json()["status"] == "eligible"
    try:
        for ddl, _label in (("CREATE TABLE public.zz_acctdel_unknown_ref (id serial PRIMARY KEY, user_id uuid REFERENCES public.users(id))", "public.zz_acctdel_unknown_ref.user_id"),
                           ("CREATE TABLE public.zz_acctdel_unknown_child (id serial PRIMARY KEY, session_id uuid REFERENCES public.chat_sessions(id) ON DELETE CASCADE)", "public.zz_acctdel_unknown_child.session_id")):
            await fx.execute(ddl)
            before = await snapshot(fx)
            async with _client() as c:
                p = await preview(c, admin, target)
                d = await delete(c, admin, target, email)
            assert p.json()["status"] == "blocked" and p.json()["reasonCode"] == "UNKNOWN_DEPENDENCY", p.json()
            assert d.status_code == 409 and d.json()["message"]["code"] == "UNKNOWN_DEPENDENCY"
            assert delta(before, await snapshot(fx)) == {"admin_account_deletion_events": 1}
            await fx.execute(ddl.split("(")[0].replace("CREATE TABLE", "DROP TABLE"))
    finally:
        await fx.execute("DROP TABLE IF EXISTS public.zz_acctdel_unknown_ref")
        await fx.execute("DROP TABLE IF EXISTS public.zz_acctdel_unknown_child")
    async with _client() as c:
        assert (await preview(c, admin, target)).json()["status"] == "eligible"


async def test_changed_delete_rule_of_a_reviewed_fk_is_unknown(fx):
    """A reviewed FK whose ON DELETE rule changes (here: a RESTRICT turned into CASCADE) is no longer the reviewed one => blocked. Rolled back."""
    admin, _ = await mk_user(fx, "admin")
    target, _ = await mk_user(fx, "student")
    tr = fx.transaction()
    await tr.start()
    try:
        con = await fx.fetchval("SELECT conname FROM pg_constraint WHERE conrelid = 'public.user_consents'::regclass AND contype = 'f'")
        await fx.execute(f'ALTER TABLE public.user_consents DROP CONSTRAINT "{con}"')
        await fx.execute(f'ALTER TABLE public.user_consents ADD CONSTRAINT "{con}" FOREIGN KEY (user_id) REFERENCES public.identity_principals(id) ON DELETE CASCADE')
        r = await fx.fetchval("SELECT public.admin_account_deletion_check($1, $2)", admin, target)
        assert '"UNKNOWN_DEPENDENCY"' in r and "user_consents.user_id" in r
    finally:
        await tr.rollback()


# ===================================================================================== allowlist / success
async def test_eligible_accounts_delete_only_their_allowlisted_rows(fx):
    admin, _ = await mk_user(fx, "admin")
    teacher, _ = await mk_user(fx, "teacher")
    other, _ = await mk_user(fx, "student")
    course, lesson = await mk_course(fx, teacher, lesson=True)
    page = await mk_page(fx, lesson)
    student, s_email = await mk_user(fx, "student")
    empty_teacher, t_email = await mk_user(fx, "teacher")
    # the student's own allowlisted rows
    await fx.execute("INSERT INTO public.enrollments (id, user_id, course_id, enrolled_at, progress_percent, completed_lessons_count) VALUES ($1, $2, $3, now(), 0, 0)", uuid.uuid4(), student, course)
    await fx.execute("INSERT INTO public.progress (id, user_id, lesson_id, status) VALUES ($1, $2, $3, 'in_progress')", uuid.uuid4(), student, lesson)
    await mk_chat(fx, student, lesson, messages=3)
    await fx.execute("INSERT INTO public.student_notes (id, user_id, slide_page_id, content) VALUES ($1, $2, $3, 'synthetic')", uuid.uuid4(), student, page)
    await fx.execute("INSERT INTO public.support_requests (id, user_id, message, status) VALUES ($1, $2, 'synthetic', 'open')", uuid.uuid4(), student)
    await fx.execute("INSERT INTO public.password_reset_tokens (id, user_id, token_hash, expires_at) VALUES ($1, $2, $3, now() + interval '1 hour')",
                     uuid.uuid4(), student, uuid.uuid4().hex + uuid.uuid4().hex)
    # other users' rows in the same course/lesson: must survive
    await fx.execute("INSERT INTO public.enrollments (id, user_id, course_id, enrolled_at, progress_percent, completed_lessons_count) VALUES ($1, $2, $3, now(), 0, 0)", uuid.uuid4(), other, course)
    await mk_chat(fx, other, lesson, messages=2)
    await fx.execute("INSERT INTO public.student_notes (id, user_id, slide_page_id, content) VALUES ($1, $2, $3, 'synthetic other')", uuid.uuid4(), other, page)
    # the empty teacher: one course with nothing in it
    empty_course, _ = await mk_course(fx, empty_teacher)

    async with _client() as c:
        p = await preview(c, admin, student)
        before = await snapshot(fx)
        d = await delete(c, admin, student, s_email)
        after_student = await snapshot(fx)
        p2 = await preview(c, admin, empty_teacher)
        d2 = await delete(c, admin, empty_teacher, t_email)
        after_teacher = await snapshot(fx)
        gone = await c.get(f"{API}/account-deletion/status", headers=_auth(student, "student"))   # a deleted account's token stops working
    pb = p.json()
    assert pb["status"] == "eligible" and pb["reasonCode"] == "ELIGIBLE" and pb["recommendation"] is None, pb
    assert pb["dependencyCounts"]["allowed"] == {"enrollments": 1, "progress": 1, "chat_sessions": 1, "chat_messages": 3, "student_notes": 1,
                                                  "support_requests": 1, "password_reset_tokens": 1, "courses": 0}
    assert pb["email"] == s_email and pb["role"] == "student" and "hashedPassword" not in pb and "hashed_password" not in str(pb)
    assert d.status_code == 200, d.text
    body = d.json()
    assert body["status"] == "deleted" and body["replayed"] is False
    expected = {"enrollments": 1, "progress": 1, "chat_sessions": 1, "chat_messages": 3, "student_notes": 1, "support_requests": 1,
                "password_reset_tokens": 1, "courses": 0, "users": 1}
    assert body["deletedCounts"] == expected
    assert delta(before, after_student) == {"users": -1, "enrollments": -1, "progress": -1, "chat_sessions": -1, "chat_messages": -3,
                                            "student_notes": -1, "support_requests": -1, "password_reset_tokens": -1, "admin_account_deletion_events": 1,
                                            "retired_login_emails": 1,   # i7f2d4e6a8b0: a deleted login e-mail is retired (no re-registration)
                                            "account_audit_events": 1}   # k9h4f6a8c0d2 (G-06): removing a login writes exactly one account_audit_events row (account_deleted)
    assert await fx.fetchval("SELECT count(*) FROM public.enrollments WHERE user_id = $1", other) == 1
    assert await fx.fetchval("SELECT count(*) FROM public.chat_sessions WHERE user_id = $1", other) == 1
    assert await fx.fetchval("SELECT count(*) FROM public.student_notes WHERE user_id = $1", other) == 1
    assert await fx.fetchval("SELECT count(*) FROM public.courses WHERE id = $1", course) == 1
    assert p2.json()["status"] == "eligible" and p2.json()["dependencyCounts"]["allowed"]["courses"] == 1
    assert d2.status_code == 200 and d2.json()["deletedCounts"]["courses"] == 1
    assert delta(after_student, after_teacher) == {"users": -1, "courses": -1, "admin_account_deletion_events": 1, "retired_login_emails": 1,
                                                    "account_audit_events": 1}   # k9h4f6a8c0d2 (G-06): removing a login writes exactly one account_audit_events row (account_deleted)
    assert await fx.fetchval("SELECT count(*) FROM public.courses WHERE id = $1", empty_course) == 0
    assert gone.status_code == 401

    rows = await audit_rows(fx, student)
    assert len(rows) == 1 and rows[0]["outcome"] == "deleted" and rows[0]["reason_code"] == "DELETED" and rows[0]["actor_user_id"] == admin
    cols = [r["column_name"] for r in await fx.fetch("SELECT column_name FROM information_schema.columns WHERE table_name = 'admin_account_deletion_events' ORDER BY ordinal_position")]
    assert cols == ["id", "operation_id", "actor_user_id", "target_user_id", "outcome", "reason_code", "deleted_counts", "created_at"]
    flat = " ".join(str(v) for v in rows[0].values())
    assert "@" not in flat and s_email.split("@")[0] not in flat
    assert hashlib.sha256(s_email.encode()).hexdigest() not in flat


# ===================================================================================== confirmation, idempotency, concurrency
async def test_email_confirmation_is_exact_and_required(fx):
    admin, _ = await mk_user(fx, "admin")
    target, email = await mk_user(fx, "student")
    before = await snapshot(fx)
    async with _client() as c:
        wrong = await delete(c, admin, target, "someone-else@acctdel-test.example")
        case = await delete(c, admin, target, email.upper())
        missing = await c.request("DELETE", f"{API}/users/{target}", headers=_auth(admin, "admin"), json={"operationId": str(uuid.uuid4())})
        empty = await c.request("DELETE", f"{API}/users/{target}", headers=_auth(admin, "admin"), json={"confirmEmail": "", "operationId": str(uuid.uuid4())})
        no_op = await c.request("DELETE", f"{API}/users/{target}", headers=_auth(admin, "admin"), json={"confirmEmail": email})
        no_body = await c.request("DELETE", f"{API}/users/{target}", headers=_auth(admin, "admin"))
    assert wrong.status_code == case.status_code == 400 and wrong.json()["message"]["code"] == case.json()["message"]["code"] == "EMAIL_MISMATCH"
    assert missing.status_code == empty.status_code == no_op.status_code == no_body.status_code == 422
    assert delta(before, await snapshot(fx)) == {"admin_account_deletion_events": 2}   # the two rejected attempts are audited; nothing removed
    assert [r["reason_code"] for r in await audit_rows(fx, target)] == ["EMAIL_MISMATCH", "EMAIL_MISMATCH"]


async def test_duplicate_request_is_idempotent(fx):
    admin, _ = await mk_user(fx, "admin")
    target, email = await mk_user(fx, "student")
    op = uuid.uuid4()
    async with _client() as c:
        first = await delete(c, admin, target, email, op)
        again = await delete(c, admin, target, email, op)
        other_op = await delete(c, admin, target, email)
    assert first.status_code == again.status_code == 200
    assert first.json()["replayed"] is False and again.json()["replayed"] is True and again.json()["deletedCounts"] == first.json()["deletedCounts"]
    assert other_op.status_code == 404 and other_op.json()["message"]["code"] == "NOT_FOUND"
    rows = await audit_rows(fx, target)
    assert [(r["outcome"], r["reason_code"]) for r in rows] == [("deleted", "DELETED"), ("rejected", "NOT_FOUND")]


async def test_operation_id_cannot_be_reused_for_another_target(fx):
    admin, _ = await mk_user(fx, "admin")
    a, a_email = await mk_user(fx, "student")
    b, b_email = await mk_user(fx, "student")
    op = uuid.uuid4()
    async with _client() as c:
        first = await delete(c, admin, a, a_email, op)
        reuse = await delete(c, admin, b, b_email, op)
    assert first.status_code == 200
    assert reuse.status_code == 409 and reuse.json()["message"]["code"] == "OPERATION_REUSED"
    assert await fx.fetchval("SELECT count(*) FROM public.users WHERE id = $1", b) == 1


async def test_two_admins_deleting_concurrently_produce_one_outcome(fx):
    admin1, _ = await mk_user(fx, "admin")
    admin2, _ = await mk_user(fx, "admin")
    target, email = await mk_user(fx, "student")
    lesson_owner, _ = await mk_user(fx, "teacher")
    _, lesson = await mk_course(fx, lesson_owner, lesson=True)
    await mk_chat(fx, target, lesson, messages=4)
    async with _client() as c1, _client() as c2:
        r1, r2 = await asyncio.gather(delete(c1, admin1, target, email), delete(c2, admin2, target, email))
    codes = sorted([r1.status_code, r2.status_code])
    assert codes == [200, 404], (r1.text, r2.text)
    rows = await audit_rows(fx, target)
    assert sorted(r["outcome"] for r in rows) == ["deleted", "rejected"]
    assert sum(1 for r in rows if r["outcome"] == "deleted") == 1


async def test_failure_after_delete_rolls_everything_back(fx):
    """Inject a failure AFTER the rows were deleted (test-only trigger on users, removed afterwards): nothing is deleted and no audit row claims success."""
    admin, _ = await mk_user(fx, "admin")
    target, email = await mk_user(fx, "student")
    owner, _ = await mk_user(fx, "teacher")
    course, lesson = await mk_course(fx, owner, lesson=True)
    await fx.execute("INSERT INTO public.enrollments (id, user_id, course_id, enrolled_at, progress_percent, completed_lessons_count) VALUES ($1, $2, $3, now(), 0, 0)", uuid.uuid4(), target, course)
    await mk_chat(fx, target, lesson, messages=2)
    await fx.execute("CREATE FUNCTION public.zz_acctdel_fail() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'injected failure after delete'; END $$")
    await fx.execute(f"CREATE TRIGGER zz_acctdel_fail AFTER DELETE ON public.users FOR EACH ROW WHEN (OLD.id = '{target}'::uuid) EXECUTE FUNCTION public.zz_acctdel_fail()")
    op = uuid.uuid4()
    try:
        before = await snapshot(fx)
        async with _client() as c:
            d = await delete(c, admin, target, email, op)
        after = await snapshot(fx)
    finally:
        await fx.execute("DROP TRIGGER IF EXISTS zz_acctdel_fail ON public.users")
        await fx.execute("DROP FUNCTION IF EXISTS public.zz_acctdel_fail()")
    assert d.status_code == 500 and "Không có gì bị xóa" in d.json()["message"]["message"]
    assert delta(before, after) == {}
    assert await fx.fetchval("SELECT count(*) FROM public.admin_account_deletion_events WHERE operation_id = $1", op) == 0
    assert await fx.fetchval("SELECT count(*) FROM public.chat_messages m JOIN public.chat_sessions s ON s.id = m.session_id WHERE s.user_id = $1", target) == 2
    # the same operation, now without the fault, succeeds exactly once
    async with _client() as c:
        ok = await delete(c, admin, target, email, op)
    assert ok.status_code == 200 and ok.json()["deletedCounts"]["chat_messages"] == 2


async def test_missing_function_fails_safely_without_fallback(fx):
    """If the database function is not executable (e.g. migration/grants not applied), the API answers 503 and deletes nothing."""
    admin, _ = await mk_user(fx, "admin")
    target, email = await mk_user(fx, "student")
    before = await snapshot(fx)
    await fx.execute("REVOKE EXECUTE ON FUNCTION public.admin_delete_user_account(uuid, uuid, text, uuid) FROM tl_app")
    await fx.execute("REVOKE EXECUTE ON FUNCTION public.admin_account_deletion_check(uuid, uuid) FROM tl_app")
    try:
        async with _client() as c:
            p = await preview(c, admin, target)
            d = await delete(c, admin, target, email)
    finally:
        await fx.execute("GRANT EXECUTE ON FUNCTION public.admin_delete_user_account(uuid, uuid, text, uuid) TO tl_app")
        await fx.execute("GRANT EXECUTE ON FUNCTION public.admin_account_deletion_check(uuid, uuid) TO tl_app")
    assert p.status_code == d.status_code == 503 and d.json()["message"]["code"] == "deletion_unavailable"
    assert delta(before, await snapshot(fx)) == {}


# ===================================================================================== database privileges
async def test_runtime_role_privileges(fx):
    target, email = await mk_user(fx, "student")
    app_conn = await asyncpg.connect(_app_dsn())
    try:
        assert await app_conn.fetchval("SELECT current_user") == "tl_app"
        for table in ("users", "enrollments", "progress", "chat_sessions", "chat_messages", "student_notes", "support_requests",
                      "password_reset_tokens", "courses", "user_consents", "auth_security_events", "speaking_submissions"):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await app_conn.execute(f"DELETE FROM public.{table} WHERE false")
        for stmt in ("SELECT count(*) FROM public.admin_account_deletion_events", "SELECT count(*) FROM public.account_deletion_protections",
                     "SELECT count(*) FROM public.account_deletion_protection_revocations",
                     "INSERT INTO public.account_deletion_protection_revocations (email_normalized, reason) VALUES ('thanh@tlearn.com', 'x')",
                     "INSERT INTO public.admin_account_deletion_events (operation_id, actor_user_id, target_user_id, outcome, reason_code) VALUES (gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), 'blocked', 'X_Y')",
                     "INSERT INTO public.account_deletion_protections (email_normalized, reason) VALUES ('x@y.z', 'uat')",
                     f"SELECT public.account_deletion_assess('{target}'::uuid)",
                     "SET ROLE tl_account_deleter", "TRUNCATE public.users"):
            with pytest.raises((asyncpg.InsufficientPrivilegeError, asyncpg.InvalidParameterValueError)):
                await app_conn.execute(stmt)
    finally:
        await app_conn.close()
    priv = await fx.fetch(
        "SELECT p.oid::regprocedure::text AS f, has_function_privilege('tl_app', p.oid, 'EXECUTE') AS app,"
        " has_function_privilege('tl_bootstrap_authorizer', p.oid, 'EXECUTE') AS other, pg_get_userbyid(p.proowner) AS owner, p.prosecdef, p.proconfig"
        " FROM pg_proc p WHERE p.proname IN ('account_deletion_assess', 'admin_account_deletion_check', 'admin_delete_user_account',"
        " 'admin_account_deletion_record_refusal') ORDER BY 1")
    assert [(r["f"].split("(")[0], r["app"], r["other"], r["owner"], r["prosecdef"]) for r in priv] == [
        ("account_deletion_assess", False, False, "tl_account_deleter", True),
        ("admin_account_deletion_check", True, False, "tl_account_deleter", True),
        ("admin_account_deletion_record_refusal", True, False, "tl_account_deleter", True),
        ("admin_delete_user_account", True, False, "tl_account_deleter", True)]
    assert all(r["proconfig"] == ["search_path=pg_catalog, public"] for r in priv)
    role = await fx.fetchrow("SELECT rolcanlogin, rolinherit, rolsuper, rolcreaterole, rolcreatedb, rolbypassrls FROM pg_roles WHERE rolname = 'tl_account_deleter'")
    assert not any(role.values())
    assert await fx.fetchval("SELECT count(*) FROM pg_auth_members WHERE member = 'tl_account_deleter'::regrole") == 0
    deleter_deletes = sorted(r["relname"] for r in await fx.fetch(
        "SELECT c.relname FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r' AND has_table_privilege('tl_account_deleter', c.oid, 'DELETE')"))
    assert deleter_deletes == sorted(["users", "enrollments", "progress", "chat_sessions", "chat_messages", "student_notes", "support_requests", "password_reset_tokens", "courses"])
    assert await fx.fetchval("SELECT count(*) FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'"
                             " AND (has_table_privilege('tl_app', c.oid, 'DELETE') OR has_table_privilege('tl_app', c.oid, 'TRUNCATE'))") == 0


async def test_row_lock_needs_the_column_update_grant(fx):
    """Justifies the single-column UPDATE grant: without it, SELECT ... FOR UPDATE is refused for the function owner. Rolled back."""
    tr = fx.transaction()
    await tr.start()
    try:
        await fx.execute("REVOKE UPDATE (updated_at) ON public.users FROM tl_account_deleter")
        await fx.execute("SET LOCAL ROLE tl_account_deleter")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await fx.execute("SELECT 1 FROM public.users WHERE false FOR UPDATE")
    finally:
        await tr.rollback()


async def test_audit_and_protections_are_append_only(fx):
    admin, _ = await mk_user(fx, "admin")
    target, email = await mk_user(fx, "student")
    async with _client() as c:
        assert (await delete(c, admin, target, email)).status_code == 200
    for stmt in ("UPDATE public.admin_account_deletion_events SET reason_code = 'X_Y' WHERE target_user_id = $1",
                 "DELETE FROM public.admin_account_deletion_events WHERE target_user_id = $1"):
        with pytest.raises(asyncpg.IntegrityConstraintViolationError, match="append-only"):
            await fx.execute(stmt, target)        # even the superuser fixture connection is refused by the trigger
    for stmt in ("UPDATE public.account_deletion_protections SET reason = 'uat'", "DELETE FROM public.account_deletion_protections"):
        with pytest.raises(asyncpg.IntegrityConstraintViolationError, match="append-only"):
            await fx.execute(stmt)
    assert await fx.fetchval("SELECT count(*) FROM public.account_deletion_protections") == 13
    for stmt in ("UPDATE public.account_deletion_protection_revocations SET reason = reason", "DELETE FROM public.account_deletion_protection_revocations"):
        with pytest.raises(asyncpg.IntegrityConstraintViolationError, match="append-only"):
            await fx.execute(stmt)
    assert await fx.fetchval("SELECT count(*) FROM public.account_deletion_protection_revocations") == 9
    # a kept account can never be revoked, even by the superuser (CHECK)
    with pytest.raises(asyncpg.CheckViolationError):
        await fx.execute("INSERT INTO public.account_deletion_protection_revocations (email_normalized, reason)"
                         " VALUES ('admin@tlearn.edu.vn', 'owner_policy_four_accounts_20261207')")


async def test_triggers_still_enabled(fx):
    rows = await fx.fetch("SELECT tgname, tgenabled::text AS tgenabled FROM pg_trigger WHERE tgname = ANY($1::text[])", list(APPEND_ONLY_TRIGGERS))
    assert sorted(r["tgname"] for r in rows) == sorted(APPEND_ONLY_TRIGGERS) and {r["tgenabled"] for r in rows} == {"O"}
    assert await fx.fetchval("SELECT count(*) FROM pg_trigger WHERE NOT tgisinternal AND tgenabled <> 'O'") == 0
    assert await fx.fetchval("SELECT count(*) FROM pg_class WHERE relname LIKE 'zz_acctdel_%'") == 0
