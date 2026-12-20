"""Stage 3.1 / task E: authentication + role isolation of the training-data API with REAL JWT handling.

Unlike test_training_api_pg.py, `get_current_user` is NOT overridden here: every request carries a
Bearer token minted by the application's own `create_access_token` (signed with the in-process test
settings, never printed, nothing read from .env) or a deliberately broken one, and the user is
looked up in the scratch PostgreSQL. Synthetic users only; no real token or credential is used.
"""

import base64
import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

import consent_helpers as ch
from conftest import SCRATCH
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import jwt
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

import test_training_api_pg as base
from test_training_api_pg import A, S, T, submission
from app.api.v1 import training_admin, training_student, training_teacher
from app.core import security
from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.enums import AccountStatus, UserRole

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
settings = security.settings


@pytest.fixture(autouse=True)
def _wire(db_engine, tmp_path, monkeypatch):
    base._STATE["factory"] = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))


def real_auth_app() -> FastAPI:
    """The three training routers (== the flag-ON surface) with the REAL authentication dependency."""
    app = FastAPI()
    app.dependency_overrides[get_db] = base._db_override
    for r in (training_admin.router, training_teacher.router, training_student.router):
        app.include_router(r, prefix=base.P)
    assert get_current_user not in app.dependency_overrides
    return app


def client(app: FastAPI | None = None) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app or real_auth_app()), base_url="http://t")


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def tok(user, **kw) -> str:
    return security.create_access_token(str(user.id), user.role.value)


def forge(user, *, key="not-the-real-signing-key-0123456789abcdef", alg="HS256", exp=3600, typ="access", role=None) -> str:
    now = datetime.now(UTC)
    return jwt.encode({"sub": str(user.id), "type": typ, "role": role or user.role.value, "iat": now,
                       "exp": now + timedelta(seconds=exp), "jti": str(uuid.uuid4())}, key, algorithm=alg)


@pytest.fixture
async def world(db, make_user):
    w = SimpleNamespace(admin=await make_user(UserRole.ADMIN), teacher=await make_user(UserRole.TEACHER),
                        teacher2=await make_user(UserRole.TEACHER), s1=await make_user(UserRole.STUDENT),
                        s2=await make_user(UserRole.STUDENT))
    await ch.ensure_policy(db, w.admin)            # Master 4.2: approved policy + attested adults before any recording exists
    await ch.ensure_adult(db, w.admin, w.s1)
    await ch.ensure_adult(db, w.admin, w.s2)
    return w


ENDPOINTS = [("get", f"{A}/overview"), ("get", f"{A}/claims"), ("get", f"{T}/student-queue"), ("get", f"{T}/tasks")]


async def test_valid_token_works_and_every_bad_token_is_a_401(world) -> None:
    async with client() as c:
        assert (await c.get(f"{A}/overview", headers=bearer(tok(world.admin)))).status_code == 200
        assert (await c.get(f"{T}/student-queue", headers=bearer(tok(world.teacher)))).status_code == 200
        past = datetime.now(UTC) - timedelta(hours=2)
        expired = jwt.encode({"sub": str(world.admin.id), "type": "access", "role": "admin", "iat": past,
                              "exp": past + timedelta(minutes=5), "jti": "x"}, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
        none_alg = ".".join(base64.urlsafe_b64encode(json.dumps(p).encode()).rstrip(b"=").decode() for p in (
            {"alg": "none", "typ": "JWT"}, {"sub": str(world.admin.id), "type": "access", "role": "admin", "exp": 4102444800})) + "."
        bad = {
            "expired": expired,
            "wrong signature": forge(world.admin),
            "alg none": none_alg,
            "other algorithm": forge(world.admin, key=settings.jwt_secret_key, alg="HS512"),
            "refresh token as access": security.create_refresh_token(str(world.admin.id))[0],
            "reset token as access": security.create_reset_token(str(world.admin.id)),
            "garbage": "not.a.jwt",
            "empty": "",
            "unknown user": security.create_access_token(str(uuid.uuid4()), "admin"),
        }
        for name, token in bad.items():
            for method, url in ENDPOINTS:
                r = await getattr(c, method)(url, headers=bearer(token) if token else {"Authorization": "Bearer "})
                assert r.status_code == 401, (name, url, r.status_code)
        for method, url in ENDPOINTS:  # no header / wrong scheme
            assert (await getattr(c, method)(url)).status_code == 401
            assert (await getattr(c, method)(url, headers={"Authorization": f"Basic {tok(world.admin)}"})).status_code == 401


async def test_role_is_taken_from_the_database_not_from_the_token(world) -> None:
    async with client() as c:
        # a token that SAYS role=admin but belongs to a teacher/student is still just that teacher/student
        for user in (world.teacher, world.s1):
            token = forge(user, key=settings.jwt_secret_key, alg=settings.jwt_algorithm, role="admin")
            assert (await c.get(f"{A}/overview", headers=bearer(token))).status_code == 403


async def test_role_isolation_with_real_tokens(db, world) -> None:
    sub = submission(db, world.s1)
    await db.commit()
    async with client() as c:
        h = {n: bearer(tok(getattr(world, n))) for n in ("admin", "teacher", "s1", "s2")}
        for url in (f"{A}/overview", f"{A}/samples", f"{A}/external-imports", f"{A}/teacher-tasks", f"{A}/datasets", f"{A}/claims"):
            assert (await c.get(url, headers=h["admin"])).status_code == 200, url
            assert (await c.get(url, headers=h["teacher"])).status_code == 403, url  # Teacher -> Admin API
            assert (await c.get(url, headers=h["s1"])).status_code == 403, url  # Student -> Admin API
        for url in (f"{T}/student-queue", f"{T}/tasks", f"{T}/claims"):
            assert (await c.get(url, headers=h["teacher"])).status_code == 200, url
            assert (await c.get(url, headers=h["s1"])).status_code == 403, url
            assert (await c.get(url, headers=h["admin"])).status_code == 403, url  # admin uses its own API
        # student consent endpoints: owner student only
        u = f"{S}/{sub.id}/training-consent"
        assert (await c.get(u, headers=h["s1"])).status_code == 200
        assert (await c.get(u, headers=h["s2"])).status_code == 404  # someone else's recording
        assert (await c.get(u, headers=h["teacher"])).status_code == 403
        assert (await c.get(u, headers=h["admin"])).status_code == 403
        assert (await c.get(u)).status_code == 401
        assert (await c.put(u, headers=h["s2"], json=await ch.consent_json(db))).status_code == 404
        assert (await c.delete(u, headers=h["s2"])).status_code == 404


async def test_unclaimed_and_foreign_samples_are_unreachable_for_teachers(db, world) -> None:
    sub = submission(db, world.s1)
    await db.commit()
    th, t2h, sh, ah = (bearer(tok(u)) for u in (world.teacher, world.teacher2, world.s1, world.admin))
    async with client() as c:
        assert (await c.put(f"{S}/{sub.id}/training-consent", headers=sh, json=await ch.consent_json(db))).status_code == 200
        sid = (await db.execute(text("SELECT id::text FROM training_samples WHERE source_record_id=:i"), {"i": sub.id})).scalar()
        for path in (f"{T}/samples/{sid}", f"{T}/samples/{sid}/audio"):  # unclaimed
            assert (await c.get(path, headers=th)).status_code == 404
        assert (await c.post(f"{T}/samples/{sid}/revisions", headers=th, json={"correctedTranscript": "x", "independent": True})).status_code == 404
        assert (await c.post(f"{T}/samples/{sid}/submit", headers=th)).status_code == 404
        assert (await c.post(f"{T}/student-queue/{sid}/claim", headers=th)).status_code == 201
        assert (await c.get(f"{T}/samples/{sid}/audio", headers=th)).status_code == 200
        for path in (f"{T}/samples/{sid}", f"{T}/samples/{sid}/audio"):  # another teacher, after the claim
            assert (await c.get(path, headers=t2h)).status_code == 404
        assert (await c.post(f"{T}/samples/{sid}/reveal-ai", headers=t2h)).status_code == 404
        assert (await c.get(f"{A}/samples/{sid}/audio", headers=th)).status_code == 403
        assert (await c.get(f"{A}/samples/{sid}/audio", headers=ah)).status_code == 200


async def test_deactivated_and_unactivated_accounts_lose_access(db, world, make_user) -> None:
    ghost = await make_user(UserRole.TEACHER, active=False)
    pending = await make_user(UserRole.TEACHER)
    await db.execute(text("UPDATE users SET account_status=:s WHERE id=:i"), {"s": AccountStatus.PENDING_ACTIVATION.value, "i": pending.id})
    await db.commit()
    async with client() as c:
        assert (await c.get(f"{T}/student-queue", headers=bearer(tok(ghost)))).status_code == 401  # deactivated
        assert (await c.get(f"{T}/student-queue", headers=bearer(tok(pending)))).status_code in (401, 403)  # awaiting activation
        assert (await c.get(f"{T}/student-queue", headers=bearer(tok(world.teacher)))).status_code == 200


async def test_flag_off_means_404_and_flag_on_still_enforces_roles(world) -> None:
    from app.main import app as real_app  # the production app object: flags are OFF in this environment

    assert settings.training_data_api_enabled is False and settings.model_registry_api_enabled is False
    real_app.dependency_overrides[get_db] = base._db_override
    try:
        async with client(real_app) as c:
            for token in (tok(world.admin), tok(world.teacher), tok(world.s1), None):
                h = bearer(token) if token else {}
                for url in (f"{base.P}/admin/training-data/overview", f"{base.P}/teacher/training-data/tasks",
                            f"{base.P}/admin/ai/models", f"{base.P}/speaking/training-consents"):
                    r = await c.get(url, headers=h)
                    assert r.status_code in (404, 405), (url, r.status_code)  # not an existing route -> never 200/403
        paths = real_app.openapi()["paths"]
        assert not any("training-data" in p or "training-consent" in p for p in paths)
    finally:
        real_app.dependency_overrides.pop(get_db, None)
    # flag ON (the same routers, enabled for this test): authentication and roles are enforced
    async with client() as c:
        assert (await c.get(f"{A}/overview", headers=bearer(tok(world.admin)))).status_code == 200
        assert (await c.get(f"{A}/overview", headers=bearer(tok(world.teacher)))).status_code == 403
        assert (await c.get(f"{A}/overview")).status_code == 401
