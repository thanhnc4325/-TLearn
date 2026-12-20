"""Account-level student consents enforced by the BACKEND (login / register / refresh / every protected endpoint). Owner directive 2026-12-15: only service processing is required;
AI training is an independent, optional choice that never gates access (training paths keep checking it themselves).
Synthetic accounts only (example.com), scratch DB only."""
import uuid

import pytest
from conftest import SCRATCH
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.v1 import auth
from app.core.config import get_settings
from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.enums import AccountStatus, UserRole
from app.models.user import User
from app.services import consent_service

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
PW = "pw-scratch-1"
BOTH = {"serviceProcessing": True, "aiTraining": True}


@pytest.fixture
def client(db_engine, monkeypatch):
    monkeypatch.setattr(get_settings(), "consent_enforcement_enabled", True)
    factory = async_sessionmaker(db_engine, expire_on_commit=False)

    async def _db():
        async with factory() as s:
            yield s

    app = FastAPI()
    app.dependency_overrides[get_db] = _db
    app.include_router(auth.router, prefix="/api/v1")

    @app.get("/protected")
    async def protected(u: User = Depends(get_current_user)):
        return {"ok": True}

    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


async def mk(make_user, role=UserRole.STUDENT):
    u = await make_user(role)
    u.account_status = AccountStatus.ACTIVE
    return u


async def login(c, u, consents=None):
    body = {"email": u.email, "password": PW}
    if consents is not None:
        body["consents"] = consents
    return await c.post("/api/v1/auth/login", json=body)


async def test_login_without_consent_is_refused_and_issues_nothing(client, make_user):
    u = await mk(make_user)
    async with client as c:
        for c_body in (None, {}, {"aiTraining": True}, {"serviceProcessing": False, "aiTraining": True}):
            r = await login(c, u, c_body)
            assert r.status_code == 403 and r.json()["detail"]["code"] == "consent_required"
            assert "set-cookie" not in r.headers and "token" not in r.json()
            assert r.json()["detail"]["missing"] == ["service_processing"] and {d["type"] for d in r.json()["detail"]["documents"]} == {"service_processing"}


async def test_both_ticked_logs_in_and_records_history(client, make_user, db):
    u = await mk(make_user)
    async with client as c:
        r = await login(c, u, BOTH)
        assert r.status_code == 200 and r.json()["token"]
        tok = r.json()["token"]
        h = (await c.get("/api/v1/auth/consents", headers={"Authorization": f"Bearer {tok}"})).json()
        assert h["complete"] and len(h["history"]) == 2 and {x["source"] for x in h["history"]} == {"login"}
        assert all(len(x["sha256"]) == 64 and x["version"] for x in h["history"])
        # second login needs no ticks
        assert (await login(c, u)).status_code == 200


async def test_staff_not_gated(client, make_user):
    async with client as c:
        for role in (UserRole.TEACHER, UserRole.ADMIN):
            u = await mk(make_user, role)
            assert (await login(c, u)).status_code == 200


async def test_withdraw_blocks_everything_but_consent_endpoints_and_regrant(client, make_user):
    u = await mk(make_user)
    async with client as c:
        tok = (await login(c, u, BOTH)).json()["token"]
        h = {"Authorization": f"Bearer {tok}"}
        assert (await c.get("/protected", headers=h)).status_code == 200
        r = await c.post("/api/v1/auth/consents/withdraw", headers=h, json={"consentType": "service_processing", "reason": "test"})
        assert r.status_code == 200 and r.json()["missing"] == ["service_processing"]
        blocked = await c.get("/protected", headers=h)
        assert blocked.status_code == 403 and blocked.json()["detail"]["missing"] == ["service_processing"]
        assert (await c.get("/api/v1/auth/me", headers=h)).status_code == 200
        assert (await login(c, u)).status_code == 403
        assert (await login(c, u, {"serviceProcessing": True, "aiTraining": False})).status_code == 200  # only the missing one must be ticked
        assert (await c.get("/protected", headers=h)).status_code == 200


async def test_independent_withdrawal_of_training_only(client, make_user):
    u = await mk(make_user)
    async with client as c:
        h = {"Authorization": f"Bearer {(await login(c, u, BOTH)).json()['token']}"}
        r = await c.post("/api/v1/auth/consents/withdraw", headers=h, json={"consentType": "ai_training"})
        assert r.json()["missing"] == [] and r.json()["complete"] is True
        assert {x["type"]: x["status"] for x in r.json()["consents"]} == {"service_processing": "granted", "ai_training": "withdrawn"}
        assert (await c.get("/protected", headers=h)).status_code == 200      # the session goes on
        assert (await login(c, u)).status_code == 200                         # and so does the next sign-in, without any tick
        assert (await c.post("/api/v1/auth/consents/withdraw", headers=h, json={"consentType": "bogus"})).status_code == 422


async def test_refresh_is_gated(client, make_user, db):
    u = await mk(make_user)
    async with client as c:
        r = await login(c, u, BOTH)
        cookie = r.cookies.get("tlearn_refresh_token")
        h = {"Authorization": f"Bearer {r.json()['token']}"}
        await c.post("/api/v1/auth/consents/withdraw", headers=h, json={"consentType": "service_processing"})
        rr = await c.post("/api/v1/auth/refresh", json={"refreshToken": cookie})
        assert rr.status_code == 403 and rr.json()["detail"]["code"] == "consent_required"


async def test_version_change_requires_reconsent(client, make_user, monkeypatch):
    u = await mk(make_user)
    async with client as c:
        assert (await login(c, u, BOTH)).status_code == 200
        monkeypatch.setitem(consent_service._DOCS[consent_service.TRAINING], "version", "9999-test")
        assert (await login(c, u)).status_code == 200                         # a new AI-training text never locks anybody out
        monkeypatch.setitem(consent_service._DOCS[consent_service.SERVICE], "version", "9999-test")
        r = await login(c, u)
        assert r.status_code == 403 and r.json()["detail"]["missing"] == ["service_processing"]
        assert (await login(c, u, {"serviceProcessing": True})).status_code == 200


async def test_register_and_login_need_only_the_service_consent(client, db):
    """No AI-training consent row is created for somebody who did not choose it."""
    email = f"reg-{uuid.uuid4().hex[:8]}@example.com"
    async with client as c:
        r = await c.post("/api/v1/auth/register", json={"email": email, "password": PW, "fullName": "Synthetic", "role": "student", "consents": {"serviceProcessing": True, "aiTraining": False}})
        assert r.status_code == 200
        h = {"Authorization": f"Bearer {r.json()['token']}"}
        assert (await c.get("/protected", headers=h)).status_code == 200
        assert (await c.post("/api/v1/auth/login", json={"email": email, "password": PW})).status_code == 200
        rr = await c.post("/api/v1/auth/refresh", json={"refreshToken": r.cookies.get("tlearn_refresh_token")})
        assert rr.status_code == 200
    types = (await db.execute(text("select uc.consent_type from user_consents uc join users u on u.id = uc.user_id where u.email = :e"), {"e": email})).scalars().all()
    assert types == ["service_processing"]


async def test_register_requires_the_service_consent_before_the_account_exists(client, db):
    email = f"reg-{uuid.uuid4().hex[:8]}@example.com"
    body = {"email": email, "password": PW, "fullName": "Synthetic", "role": "student"}
    async with client as c:
        r = await c.post("/api/v1/auth/register", json=body)
        assert r.status_code == 403
        assert (await db.execute(text("select count(*) from users where email=:e"), {"e": email})).scalar() == 0
        r = await c.post("/api/v1/auth/register", json={**body, "consents": BOTH})
        assert r.status_code == 200 and r.json()["token"]
        n = (await db.execute(text("select count(*) from user_consents uc join users u on u.id=uc.user_id where u.email=:e and uc.source='register'"), {"e": email})).scalar()
        assert n == 2


async def test_history_is_append_only(client, make_user, db):
    u = await mk(make_user)
    async with client as c:
        await login(c, u, BOTH)
    uid = u.id
    for sql in ("update user_consents set status='withdrawn' where user_id=:u", "delete from user_consents where user_id=:u"):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql), {"u": uid})
        await db.rollback()
    with pytest.raises(DBAPIError):
        await db.execute(text("insert into user_consents(user_id,consent_type,status,document_version,document_sha256,source) values(:u,'bogus','granted','v',repeat('a',64),'login')"), {"u": uid})


async def test_documents_public_and_flag_off_means_no_gate(client, make_user, monkeypatch):
    async with client as c:
        d = (await c.get("/api/v1/auth/consent-documents")).json()
        assert d["enforced"] is True and [x["type"] for x in d["documents"]] == ["service_processing", "ai_training"]
        assert all(x["legalStatus"] == "draft_pending_owner_legal_review" for x in d["documents"])
        monkeypatch.setattr(get_settings(), "consent_enforcement_enabled", False)
        u = await mk(make_user)
        assert (await login(c, u)).status_code == 200


# ---------------------------------------------------------------- Round 10 follow-up: "ask only when the backend says a consent is missing"
async def rows(db, u) -> int:
    """LOGIN consent rows only (service_processing / ai_training). A Teacher's separate labelling-programme consent (E2E 2026-12-09, same append-only table) is not a login consent."""
    return (await db.execute(text("select count(*) from user_consents where user_id=:u and consent_type in ('service_processing', 'ai_training')"), {"u": u.id})).scalar_one()


async def state_of(db, u, withdrawn=()):
    """valid student whose given consents were then withdrawn (history stays append-only)"""
    for t in withdrawn:
        await consent_service.withdraw(db, u, t, "test")


@pytest.mark.parametrize("missing_type,other_tick", [("service_processing", "aiTraining")])
async def test_only_the_missing_consent_is_reported_and_ticking_the_other_never_grants_a_session(client, make_user, db, missing_type, other_tick):
    u = await mk(make_user)
    async with client as c:
        assert (await login(c, u, BOTH)).status_code == 200
        await state_of(db, u, withdrawn=[missing_type])
        n0 = await rows(db, u)
        for body in (None, {other_tick: True}):
            r = await login(c, u, body)
            assert r.status_code == 403 and r.json()["detail"]["code"] == "consent_required" and r.json()["detail"]["missing"] == [missing_type]
            assert "token" not in r.json() and "set-cookie" not in r.headers
        assert await rows(db, u) == n0                                          # refusals write nothing
        r = await login(c, u, BOTH)                                             # the UI sends both ticks; the backend grants only what is missing
        assert r.status_code == 200 and r.json()["token"]
        assert await rows(db, u) == n0 + 1                                      # exactly one new history row, none duplicated for the consent already in effect


async def test_both_missing_needs_the_service_tick_and_an_ai_training_tick_alone_issues_nothing(client, make_user, db):
    u = await mk(make_user)
    async with client as c:
        assert (await login(c, u, BOTH)).status_code == 200
        await state_of(db, u, withdrawn=["service_processing", "ai_training"])
        n0 = await rows(db, u)
        for body in (None, {"aiTraining": True}):
            r = await login(c, u, body)
            assert r.status_code == 403 and r.json()["detail"]["missing"] == ["service_processing"] and "token" not in r.json()
        assert await rows(db, u) == n0
        assert (await login(c, u, BOTH)).status_code == 200 and await rows(db, u) == n0 + 2


async def test_valid_student_and_staff_log_in_without_ticks_and_create_no_history(client, make_user, db):
    s = await mk(make_user)
    async with client as c:
        assert (await login(c, s, BOTH)).status_code == 200
        n0 = await rows(db, s)
        assert (await login(c, s)).status_code == 200 and (await login(c, s, {})).status_code == 200 and (await login(c, s, BOTH)).status_code == 200
        assert await rows(db, s) == n0                                          # no duplicate consent history for an account that already has both
        for role in (UserRole.TEACHER, UserRole.ADMIN):
            u = await mk(make_user, role)
            assert (await login(c, u)).status_code == 200 and (await login(c, u, BOTH)).status_code == 200
            assert await rows(db, u) == 0                                       # staff never get consent rows, even if ticks are sent


async def test_a_wrong_password_never_reveals_consent_state(client, make_user, db):
    missing = await mk(make_user)
    valid = await mk(make_user)
    async with client as c:
        assert (await login(c, missing, BOTH)).status_code == 200
        await state_of(db, missing, withdrawn=["service_processing"])
        assert (await login(c, valid, BOTH)).status_code == 200
        bodies = []
        for email in (missing.email, valid.email, f"nobody-{uuid.uuid4().hex[:6]}@example.com"):
            for consents in (None, BOTH):
                b = {"email": email, "password": "definitely-wrong-password"}
                if consents:
                    b["consents"] = consents
                r = await c.post("/api/v1/auth/login", json=b)
                assert r.status_code == 401 and "consent" not in r.text.lower() and "token" not in r.json()
                bodies.append(r.json())
        assert all(b == bodies[0] for b in bodies)                              # identical answer for: consent missing / consent valid / no such account
